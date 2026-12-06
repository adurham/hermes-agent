"""Per-turn memory extraction timeout is separate from the inline (pre-compress / session-end) timeout.

Measured 2026-12-05: with the shared 30 s timeout, ~1 in 3 per-turn calls to the local Studio timed out and fell back to cloud,
because a 40-50K-token background review prefills on the same GPU for 30-45 s. Per-turn extraction runs in a background thread
nobody waits on, so it can wait; pre-compress and session-end run inline and keep the short shared timeout.
"""

from __future__ import annotations

import time
from unittest.mock import patch

from tools.memory_extraction import extractor as mex_extractor


def _cfg(**over):
    base = {
        "model": None, "provider": None, "timeout": 30, "timeout_per_turn": 30, "timeout_session_end": 30,
        "max_tokens_per_turn": 1024, "max_tokens_session_end": 2048,
        "include_pre_compress": True, "auto_commit_session_end": False,
    }
    base.update(over)
    return base


def _config_with(aux: dict):
    """_get_extraction_config() against a fake load_config()."""
    with patch("hermes_cli.config.load_config", return_value={"auxiliary": aux}):
        return mex_extractor._get_extraction_config()


def test_timeout_per_turn_defaults_to_the_shared_timeout():
    # Nothing set: behaviour is unchanged.
    assert _config_with({"memory_extraction": {}})["timeout_per_turn"] == 30
    assert _config_with({"memory_extraction": {"timeout": 45}})["timeout_per_turn"] == 45


def test_timeout_per_turn_is_read_independently():
    cfg = _config_with({"memory_extraction": {"timeout": 30, "timeout_per_turn": 180}})
    assert cfg["timeout"] == 30 and cfg["timeout_per_turn"] == 180


def test_timeout_per_turn_provider_first_schema():
    aux = {"defaults": {"memory_extraction": {"timeout": 30, "timeout_per_turn": 120}}}
    with patch("agent.auxiliary_client._aux_schema_is_provider_first", return_value=True):
        cfg = _config_with(aux)
    assert cfg["timeout"] == 30 and cfg["timeout_per_turn"] == 120


def test_per_turn_thread_passes_its_own_timeout(monkeypatch):
    seen = {}

    def fake_llm(*, system, user, max_tokens, timeout=None):
        seen["timeout"] = timeout
        return '{"entries": []}'

    monkeypatch.setattr(mex_extractor, "_call_extraction_llm", fake_llm)
    monkeypatch.setattr(mex_extractor, "is_enabled", lambda: True)
    monkeypatch.setattr(mex_extractor, "_get_extraction_config", lambda: _cfg(timeout=30, timeout_per_turn=180))
    mex_extractor.on_turn_end("sid-timeout", "user message", "assistant reply")
    for _ in range(50):
        if "timeout" in seen:
            break
        time.sleep(0.1)
    assert seen.get("timeout") == 180


def test_pre_compress_keeps_the_short_inline_timeout(monkeypatch):
    seen = {}

    def fake_llm(*, system, user, max_tokens, timeout=None):
        seen["timeout"] = timeout
        return '{"entries": []}'

    monkeypatch.setattr(mex_extractor, "_call_extraction_llm", fake_llm)
    monkeypatch.setattr(mex_extractor, "is_enabled", lambda: True)
    monkeypatch.setattr(mex_extractor, "_get_extraction_config", lambda: _cfg(timeout=30, timeout_per_turn=180))
    mex_extractor.on_pre_compress("sid-pc", [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}])
    # inline path: no explicit timeout, so _call_extraction_llm falls back to cfg["timeout"] (30), not the per-turn value
    assert seen.get("timeout") in (None, 30)


# ---- telemetry: every call records its kind, wall time, answering model and timeout; a lost call is recorded too ----

class _Msg:
    def __init__(self, content): self.content = content

class _Choice:
    def __init__(self, content, finish="stop"): self.message = _Msg(content); self.finish_reason = finish

class _Resp:
    def __init__(self, content, model="local-qwen"):
        self.choices = [_Choice(content)]
        self.model = model
        self.usage = None


def _capture_telemetry(monkeypatch):
    rows = []
    monkeypatch.setattr(mex_extractor, "_log_telemetry", lambda r: rows.append(r))
    return rows


def test_call_kind_is_identified_from_the_system_prompt():
    from tools.memory_extraction import prompts as P
    assert mex_extractor._call_kind(P.PER_TURN_SYSTEM) == "per_turn"
    assert mex_extractor._call_kind(P.PRE_COMPRESS_SYSTEM) == "pre_compress"
    assert mex_extractor._call_kind(P.SESSION_END_SYSTEM) == "session_end"
    assert mex_extractor._call_kind("something else") == "other"


def test_a_successful_call_logs_kind_wall_model_and_timeout(monkeypatch):
    from tools.memory_extraction import prompts as P
    rows = _capture_telemetry(monkeypatch)
    monkeypatch.setattr(mex_extractor, "_get_extraction_config", lambda: _cfg())
    monkeypatch.setattr("agent.auxiliary_client.call_llm", lambda **kw: _Resp('{"entries": []}'))
    out = mex_extractor._call_extraction_llm(system=P.PER_TURN_SYSTEM, user="u", max_tokens=100, timeout=77)
    assert out == '{"entries": []}'
    r = rows[-1]
    assert r["kind"] == "per_turn" and r["timeout"] == 77 and r["model"] == "local-qwen" and r["finish_reason"] == "stop"
    assert isinstance(r["wall_s"], float) and "error" not in r


def test_a_lost_call_is_logged_and_still_raises(monkeypatch):
    from tools.memory_extraction import prompts as P
    rows = _capture_telemetry(monkeypatch)
    monkeypatch.setattr(mex_extractor, "_get_extraction_config", lambda: _cfg())

    def boom(**kw):
        raise TimeoutError("all fallbacks exhausted")

    monkeypatch.setattr("agent.auxiliary_client.call_llm", boom)
    try:
        mex_extractor._call_extraction_llm(system=P.PER_TURN_SYSTEM, user="u", max_tokens=100)
        raise AssertionError("must re-raise so callers keep their existing failure handling")
    except TimeoutError:
        pass
    r = rows[-1]
    assert r["kind"] == "per_turn" and r["error"] == "TimeoutError" and "output_chars" not in r


# ---- session end: long timeout when nobody waits (non-interactive), short inline timeout for a person at the exit prompt ----

def _run_session_end(monkeypatch, *, interactive, cfg_over=None):
    calls = []

    def fake_llm(*, system, user, max_tokens, timeout=None):
        calls.append({"system": system[:20], "timeout": timeout})
        return '{"entries": []}'

    monkeypatch.setattr(mex_extractor, "_call_extraction_llm", fake_llm)
    monkeypatch.setattr(mex_extractor, "is_enabled", lambda: True)
    monkeypatch.setattr(mex_extractor, "_get_extraction_config",
                        lambda: _cfg(timeout=30, timeout_per_turn=180, timeout_session_end=180, **(cfg_over or {})))
    monkeypatch.setattr(mex_extractor._buffer, "get_session_entries", lambda sid: [])
    # one fake warm-store candidate so propose_cleanup actually reaches its LLM call
    monkeypatch.setattr(mex_extractor, "_gather_cleanup_candidates",
                        lambda *a, **k: [{"fact_id": 1, "content": "x", "category": "general"}])
    try:
        mex_extractor.on_session_end("sid-end", [{"role": "user", "content": "hi"}], interactive=interactive)
    except Exception:
        pass
    return calls


def test_non_interactive_session_end_uses_the_long_timeout_for_both_passes(monkeypatch):
    calls = _run_session_end(monkeypatch, interactive=False)
    assert calls, "session end made no LLM calls"
    assert all(c["timeout"] == 180 for c in calls), calls


def test_interactive_session_end_keeps_the_short_inline_timeout(monkeypatch):
    calls = _run_session_end(monkeypatch, interactive=True)
    assert calls and all(c["timeout"] in (None, 30) for c in calls), calls


def test_timeout_session_end_defaults_to_the_shared_timeout():
    assert _config_with({"memory_extraction": {}})["timeout_session_end"] == 30
    assert _config_with({"memory_extraction": {"timeout": 45}})["timeout_session_end"] == 45
    cfg = _config_with({"memory_extraction": {"timeout": 30, "timeout_session_end": 180}})
    assert cfg["timeout"] == 30 and cfg["timeout_session_end"] == 180
