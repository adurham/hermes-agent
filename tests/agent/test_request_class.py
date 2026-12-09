"""Explicit request class (``request_class_header``): opt-in per provider, fail-closed labels, aux calls capped by their owner."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from agent import auxiliary_client as aux
from agent import request_class as rc
from agent.chat_completion_helpers import build_api_kwargs
from run_agent import AIAgent

_BASE = "http://100.91.246.26:52600/v1"
_HEADER = "X-MLX-Class"
_MSGS = [{"role": "user", "content": "hello"}]


def _providers(with_header: bool):
    entry = {"name": "studio-mlx", "provider_key": "studio-mlx", "base_url": _BASE}
    if with_header:
        entry["request_class_header"] = _HEADER
    return patch("hermes_cli.config.get_compatible_custom_providers", return_value=[entry])


def _agent(platform="cli", **attrs):
    agent = AIAgent(
        api_key="k", base_url=_BASE, model="m", provider="studio-mlx", api_mode="chat_completions",
        quiet_mode=True, skip_context_files=True, skip_memory=True, platform=platform, session_id="s1",
    )
    for key, value in attrs.items():
        setattr(agent, key, value)
    return agent


def _sent(agent):
    return (build_api_kwargs(agent, _MSGS).get("extra_headers") or {}).get(_HEADER)


def test_human_platforms_are_interactive_and_everything_else_is_not():
    with _providers(True):
        assert _sent(_agent("cli")) == "interactive"
        assert _sent(_agent("telegram")) == "interactive"
        assert _sent(_agent("cron")) == "normal"          # fail-closed: an unlisted platform is never interactive
        assert _sent(_agent("api_server")) == "normal"
        assert _sent(_agent("some-new-platform")) == "normal"


def test_delegated_child_and_review_fork_are_background_whatever_their_platform():
    with _providers(True):
        assert _sent(_agent("cli", _delegate_depth=1)) == "background"
        assert _sent(_agent("cli", _request_class="background")) == "background"
        # an explicit class on the agent beats the platform rule in both directions
        assert _sent(_agent("cron", _request_class="interactive")) == "interactive"


def test_no_header_unless_the_provider_asked_for_it():
    with _providers(False):
        assert _sent(_agent("cli")) is None


def test_caller_pinned_header_wins_in_any_case():
    with _providers(True):
        agent = _agent("cli")
        agent.request_overrides = {"extra_headers": {"x-mlx-class": "background"}}
        headers = build_api_kwargs(agent, _MSGS)["extra_headers"]
        assert headers == {"x-mlx-class": "background"}                 # no duplicate under a second spelling


def test_aux_task_class_is_capped_by_the_owning_agent():
    with _providers(True):
        rc.set_ambient_class("interactive")
        assert rc.class_for_aux("memory_extraction") == "normal"
        assert rc.class_for_aux("compression") == "interactive"
        assert rc.class_for_aux("background_review") == "background"
        rc.set_ambient_class("background")                              # compression inside a review fork is not a human turn
        assert rc.class_for_aux("compression") == "background"
        assert rc.class_for_aux("memory_extraction") == "background"
        rc.set_ambient_class("")                                        # no owner known: nothing is ever interactive
        assert rc.class_for_aux("compression") == "normal"


def test_unmapped_aux_task_is_normal_never_interactive_and_logs_once():
    rc._WARNED_TASKS.clear()
    rc.set_ambient_class("interactive")
    with patch.object(rc.logger, "info") as log:
        assert rc.class_for_aux("brand_new_task") == "normal"
        assert rc.class_for_aux("brand_new_task") == "normal"
    assert log.call_count == 1


def test_aux_call_carries_the_header_end_to_end():
    with _providers(True):
        rc.set_ambient_class("interactive")
        headers = aux._build_call_kwargs("studio-mlx", "m", _MSGS, base_url=_BASE, task="memory_extraction").get("extra_headers") or {}
        assert headers.get(_HEADER) == "normal"
        rc.set_ambient_class("")


def test_unknown_route_and_missing_url_are_untouched():
    with _providers(True):
        kwargs = {}
        assert rc.merge_request_class_header(kwargs, "https://api.example.com/v1", "interactive") == {}
        assert rc.merge_request_class_header(kwargs, None, "interactive") == {}
        assert rc.merge_request_class_header(kwargs, _BASE, "urgent") == {}   # an invalid class is never sent


def test_review_fork_construction_marks_it_background():
    import inspect
    from agent import background_review
    assert '_request_class = "background"' in inspect.getsource(background_review)
