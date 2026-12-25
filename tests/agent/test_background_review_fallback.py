"""Background reviews honour ``auxiliary.background_review.fallback_chain``.

The review fork is a full AIAgent, not an auxiliary_client call, so it never read the per-task
chain: when the routed local model refused with a fast 503 the fork burned its retry budget and
the review was silently lost. The chain is now passed to the fork as its main-agent fallback
chain (same entry shape as every other auxiliary task: provider/model plus optional
base_url/api_key/key_env), which switches the SAME turn onto the backup route — memory/skill
writes already made are never replayed.
"""
from __future__ import annotations

from unittest.mock import patch

import agent.background_review as bg
from run_agent import AIAgent
from tests.fakes.fake_llm_provider import Error, FakeLLMServer, Text, ToolCall, write_hermes_home

_CHAIN = [
    {"provider": "ollama-cloud-team", "model": "deepseek-v4.1-flash:1214", "base_url": "https://ollama.com/v1"},
    {"provider": "nous", "model": "backup-model"},
]


def _review_parent(base_url: str, tmp_path, monkeypatch, *, extra_config: str = ""):
    home = write_hermes_home(tmp_path / "home", base_url, extra_config=extra_config)
    config = home / "config.yaml"
    config.write_text(config.read_text(encoding="utf-8").replace("api_max_retries: 1", "api_max_retries: 3"),
                      encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    return AIAgent(
        model="fake-model", provider="custom", base_url=base_url, api_key="sk-test-main",
        quiet_mode=True, skip_context_files=True, skip_memory=True, enabled_toolsets=["memory"],
    )


def test_review_fork_gets_the_configured_chain_and_fails_over_promptly():
    from tests.agent.test_background_review_cache_parity import _make_agent_stub, _make_recorder_class

    agent = _make_agent_stub(AIAgent)
    captured = {}
    with patch("run_agent.AIAgent", _make_recorder_class(captured)):
        fork, _rt, _routed = bg.build_cache_parity_fork(agent, {"fallback_chain": _CHAIN}, max_iterations=5)

    assert captured["init_kwargs"]["fallback_model"] == _CHAIN
    assert captured["init_kwargs"]["fallback_model"] is not _CHAIN  # fork cannot mutate task_cfg
    assert fork._api_max_retries == 1  # one refusal moves the review, not a 34s retry wall


def test_review_fork_without_a_chain_keeps_its_single_route():
    from tests.agent.test_background_review_cache_parity import _make_agent_stub, _make_recorder_class

    agent = _make_agent_stub(AIAgent)
    captured = {}
    with patch("run_agent.AIAgent", _make_recorder_class(captured)):
        fork, _rt, _routed = bg.build_cache_parity_fork(agent, {}, max_iterations=5)

    assert "fallback_model" not in captured["init_kwargs"]
    assert not hasattr(fork, "_api_max_retries")  # retry policy untouched


def test_fallback_chain_skips_entries_without_a_route():
    assert bg._review_fallback_chain({"fallback_chain": [
        {"provider": "openai", "model": "gpt-5"},
        {"provider": "", "model": "gpt-5"},
        {"provider": "openai"},
        "not-a-dict",
        None,
        {"provider": "nous", "model": "backup"},
    ]}) == [
        {"provider": "openai", "model": "gpt-5"},
        {"provider": "nous", "model": "backup"},
    ]
    assert bg._review_fallback_chain({"fallback_chain": "not-a-list"}) == []


def test_unresolvable_primary_route_takes_the_configured_chain():
    class _Agent:
        provider = "openai-codex"
        model = "gpt-5.5"
        _credential_pool = None
        request_overrides = {}
        max_tokens = None

        def _current_main_runtime(self):
            return {"api_key": "parent-key", "base_url": "https://chatgpt.example/backend", "api_mode": "codex_responses"}

    task_cfg = {
        "provider": "studio-mlx", "model": "qwen4-if-loaded", "base_url": "http://192.168.86.77:52600/v1",
        "fallback_chain": [{"provider": "ollama-cloud-team", "model": "deepseek-v4.1-flash:1214",
                            "base_url": "https://ollama.com/v1"}],
    }
    fallback_rp = {
        "provider": "ollama-cloud-team", "api_key": "ollama-key", "base_url": "https://ollama.com/v1",
        "api_mode": "chat_completions", "credential_pool": None, "request_overrides": {},
    }
    with patch("hermes_cli.runtime_provider.resolve_runtime_provider",
               side_effect=[RuntimeError("no local route"), fallback_rp]) as resolve:
        rt = bg._resolve_review_runtime(_Agent(), task_cfg)

    assert rt["routed"] is True
    assert (rt["provider"], rt["model"], rt["base_url"]) == (
        "ollama-cloud-team", "deepseek-v4.1-flash:1214", "https://ollama.com/v1")
    assert resolve.call_args_list[1].kwargs == {
        "requested": "ollama-cloud-team", "target_model": "deepseek-v4.1-flash:1214",
        "explicit_api_key": None, "explicit_base_url": "https://ollama.com/v1",
    }


def test_primary_503_continues_the_review_on_the_backup_route(tmp_path, monkeypatch):
    # A streaming 5xx is re-issued once non-streaming on the same route before the error is
    # classified; both requests hit the refusing primary.
    with FakeLLMServer([Error(503, "local model moved by policy")] * 2) as primary, \
         FakeLLMServer([Text("Nothing to save.")]) as backup:
        parent = _review_parent(primary.base_url, tmp_path, monkeypatch)
        task_cfg = {"fallback_chain": [{
            "provider": "custom", "model": "backup-model",
            "base_url": backup.base_url, "api_key": "sk-backup-key",
        }]}
        st = bg._ReviewForkState()
        bg._run_review_fork(parent, [{"role": "user", "content": "hello"}], "Review the conversation.",
                            task_cfg, None, st, review_memory=True)

        assert len(primary.main_requests()) == 2
        assert len(backup.main_requests()) == 1
        assert backup.main_requests()[0]["model"] == "backup-model"
        assert backup.requests[0]["auth"] == "Bearer sk-backup-key"
        assert st.review_messages, "review transcript survived the fallback"
        assert st.review_messages[-1]["role"] == "assistant"
        assert "Nothing to save" in st.review_messages[-1]["content"]
        assert st.review_usage.get("model") == "backup-model"

        parent.release_clients()


def test_backup_transient_503_keeps_the_normal_retry_budget(tmp_path, monkeypatch):
    """Only the primary hop fails fast; once the backup is bound a blip there still retries."""
    with FakeLLMServer([Error(503, "local model moved by policy")] * 2) as primary, \
         FakeLLMServer([Error(503, "backup blip"), Error(503, "backup blip"),
                        Text("Nothing to save.")]) as backup:
        parent = _review_parent(primary.base_url, tmp_path, monkeypatch)
        task_cfg = {"fallback_chain": [{
            "provider": "custom", "model": "backup-model",
            "base_url": backup.base_url, "api_key": "sk-backup-key",
        }]}
        st = bg._ReviewForkState()
        bg._run_review_fork(parent, [{"role": "user", "content": "hello"}], "Review the conversation.",
                            task_cfg, None, st, review_memory=True)

        assert len(primary.main_requests()) == 2
        assert len(backup.main_requests()) == 3  # stream 503, non-stream 503, retry succeeds
        assert st.review_messages[-1]["content"].startswith("Nothing to save")

        parent.release_clients()


def test_backup_chain_is_walked_in_configured_order(tmp_path, monkeypatch):
    with FakeLLMServer([Error(503, "local model moved by policy")] * 2) as primary, \
         FakeLLMServer(lambda _req: Error(503, "first backup refuses")) as first_backup, \
         FakeLLMServer([Text("Nothing to save.")]) as second_backup:
        parent = _review_parent(primary.base_url, tmp_path, monkeypatch)
        task_cfg = {"fallback_chain": [
            {"provider": "custom", "model": "first-backup",
             "base_url": first_backup.base_url, "api_key": "sk-first"},
            {"provider": "custom", "model": "second-backup",
             "base_url": second_backup.base_url, "api_key": "sk-second"},
        ]}
        st = bg._ReviewForkState()
        bg._run_review_fork(parent, [{"role": "user", "content": "hello"}], "Review the conversation.",
                            task_cfg, None, st, review_memory=True)

        assert len(primary.main_requests()) == 2
        assert len(first_backup.main_requests()) >= 2
        assert len(second_backup.main_requests()) == 1
        assert second_backup.main_requests()[0]["model"] == "second-backup"
        assert st.review_messages[-1]["content"].startswith("Nothing to save")

        parent.release_clients()


def test_healthy_primary_never_touches_the_backup(tmp_path, monkeypatch):
    with FakeLLMServer([Text("Nothing to save.")]) as primary, \
         FakeLLMServer([Text("must not be called")]) as backup:
        parent = _review_parent(primary.base_url, tmp_path, monkeypatch)
        task_cfg = {"fallback_chain": [{
            "provider": "custom", "model": "backup-model",
            "base_url": backup.base_url, "api_key": "sk-backup-key",
        }]}
        st = bg._ReviewForkState()
        bg._run_review_fork(parent, [{"role": "user", "content": "hello"}], "Review the conversation.",
                            task_cfg, None, st, review_memory=True)

        assert len(primary.main_requests()) == 1
        assert backup.main_requests() == []
        assert st.review_messages[-1]["content"].startswith("Nothing to save")

        parent.release_clients()


def test_unresolvable_route_and_chain_falls_back_to_parent(tmp_path, monkeypatch):
    agent = _review_parent("http://127.0.0.1:9/v1", tmp_path, monkeypatch)
    seen = []

    def resolver(**kwargs):
        seen.append(kwargs["requested"])
        raise RuntimeError("unresolvable")

    task_cfg = {"provider": "studio-mlx", "model": "qwen4-if-loaded",
                "fallback_chain": [{"provider": "ollama-cloud-team", "model": "deepseek-v4.1-flash:1214"}]}
    with patch("hermes_cli.runtime_provider.resolve_runtime_provider", side_effect=resolver), \
         patch.object(bg, "_warn_review_routing_fallback") as warn:
        rt = bg._resolve_review_runtime(agent, task_cfg)

    assert seen == ["studio-mlx", "ollama-cloud-team"]
    assert rt["routed"] is False and rt["model"] == "fake-model"
    warn.assert_called_once()

    agent.release_clients()


def test_keyless_chain_entry_uses_its_provider_credential_not_an_unrelated_env_key(tmp_path, monkeypatch):
    """The user's entry names a provider with no inline api_key: the backup request must carry
    the provider definition's key (not a decoy host-gated env key)."""
    with FakeLLMServer([Error(503, "local model moved by policy")] * 2) as primary, \
         FakeLLMServer([Text("Nothing to save.")]) as backup:
        extra = ("custom_providers:\n"
                 "  - name: ollama-cloud-team\n"
                 f"    base_url: {backup.base_url}\n"
                 "    api_key: sk-provider-definition\n")
        parent = _review_parent(primary.base_url, tmp_path, monkeypatch, extra_config=extra)
        monkeypatch.setenv("OLLAMA_API_KEY", "sk-decoy-ollama")
        task_cfg = {"fallback_chain": [{"provider": "ollama-cloud-team", "model": "backup-model"}]}
        st = bg._ReviewForkState()
        bg._run_review_fork(parent, [{"role": "user", "content": "hello"}], "Review the conversation.",
                            task_cfg, None, st, review_memory=True)

        assert len(backup.main_requests()) == 1
        assert backup.requests[0]["auth"] == "Bearer sk-provider-definition"
        assert st.review_messages[-1]["content"].startswith("Nothing to save")

        parent.release_clients()


def test_resolution_fallback_primary_keeps_normal_retries_and_skips_itself(tmp_path, monkeypatch):
    """When the task route cannot resolve, the chain entry that becomes primary is not a capped
    primary and is not handed back as its own backup; a blip on it retries normally."""
    from hermes_cli.runtime_provider import resolve_runtime_provider as real_resolve

    def resolver(**kwargs):
        if kwargs.get("requested") == "studio-mlx":
            raise RuntimeError("no local route")
        return real_resolve(**kwargs)

    with FakeLLMServer([Error(503, "backup blip"), Error(503, "backup blip"),
                        Text("Nothing to save.")]) as backup:
        parent = _review_parent("http://127.0.0.1:9/v1", tmp_path, monkeypatch)
        task_cfg = {
            "provider": "studio-mlx", "model": "qwen4-if-loaded",
            "fallback_chain": [{"provider": "custom", "model": "backup-model",
                                "base_url": backup.base_url, "api_key": "sk-backup-key"}],
        }
        st = bg._ReviewForkState()
        with patch("hermes_cli.runtime_provider.resolve_runtime_provider", side_effect=resolver):
            bg._run_review_fork(parent, [{"role": "user", "content": "hello"}], "Review the conversation.",
                                task_cfg, None, st, review_memory=True)

        assert len(backup.main_requests()) == 3  # stream 503, non-stream 503, retry succeeds
        assert st.review_messages[-1]["content"].startswith("Nothing to save")

        parent.release_clients()


def test_fallback_after_a_memory_write_never_replays_the_review(tmp_path, monkeypatch):
    primary_script = [
        ToolCall("memory", {"action": "add", "target": "memory", "content": "User prefers terse reports"}),
        Error(503, "refused after the write"),
        Error(503, "refused after the write"),
    ]
    with FakeLLMServer(primary_script) as primary, \
         FakeLLMServer([Text("Nothing to save.")]) as backup:
        parent = _review_parent(primary.base_url, tmp_path, monkeypatch)
        writes = []
        original_add = parent._memory_store.add

        def counting_add(target, content):
            writes.append((target, content))
            return original_add(target, content)

        parent._memory_store.add = counting_add
        task_cfg = {"fallback_chain": [{
            "provider": "custom", "model": "backup-model",
            "base_url": backup.base_url, "api_key": "sk-backup-key",
        }]}
        st = bg._ReviewForkState()
        bg._run_review_fork(parent, [{"role": "user", "content": "hello"}], "Review the conversation.",
                            task_cfg, None, st, review_memory=True)

        assert len(primary.main_requests()) == 3  # tool call succeeded, next API call 503'd twice
        assert len(backup.main_requests()) == 1
        assert writes == [("memory", "User prefers terse reports")], "memory write replayed on the backup"
        fallback_history = backup.main_requests()[0]["messages"]
        memory_calls = [
            tc["function"]["name"]
            for message in fallback_history for tc in (message.get("tool_calls") or [])
        ]
        assert memory_calls.count("memory") == 1
        assert any(m.get("role") == "tool" for m in fallback_history)
        assert [e for e in parent._memory_store._entries_for("memory") if "terse reports" in e] == [
            "User prefers terse reports"]

        parent.release_clients()
