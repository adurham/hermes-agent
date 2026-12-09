"""A provider fallback must not become the session's own route.

A fallback is turn-scoped (`restore_primary_runtime` undoes it next turn). Reporting the backup
route as the session's model/provider stranded a resumed chat on the backup provider: it came back
on the fallback, so the primary was never retried.

The gateway's session-row persistence half of this change is the S5-gateway-persistence slice's
RETIRE decision (gateway/run_turn_prepare.py); this file pins the agent-side view every surface
reports through.
"""

from __future__ import annotations

from types import SimpleNamespace

from agent.voice_turn_route import session_runtime_view

PRIMARY = {"model": "deepseek/deepseek-v4.1-flash", "provider": "nous",
           "base_url": "https://inference-api.nousresearch.com/v1", "api_mode": "chat_completions",
           "reasoning_config": {"effort": "high"}}


def _agent(**overrides):
    base = dict(
        model="deepseek-v4.1-flash", provider="ollama-cloud", base_url="https://ollama.com/v1",
        api_mode="chat_completions", reasoning_config={"effort": "low"},
        _fallback_activated=True, _primary_runtime=dict(PRIMARY), _voice_route_state=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class TestView:
    def test_a_fallback_turn_reports_the_session_own_route(self):
        view = session_runtime_view(_agent())
        assert (view.model, view.provider) == (PRIMARY["model"], "nous")
        assert view.base_url == PRIMARY["base_url"]
        # The session's effort, not the effort the fallback turn re-resolved.
        assert view.reasoning_config == PRIMARY["reasoning_config"]

    def test_no_fallback_returns_the_agent_itself(self):
        agent = _agent(_fallback_activated=False)
        assert session_runtime_view(agent) is agent

    def test_a_fallback_without_a_primary_snapshot_returns_the_agent(self):
        agent = _agent(_primary_runtime=None)
        assert session_runtime_view(agent) is agent

    def test_a_voice_route_still_wins(self):
        agent = _agent(_voice_route_state={"snapshot": {"model": "voice-model", "provider": "exo"},
                                           "reasoning_config": None})
        view = session_runtime_view(agent)
        assert (view.model, view.provider) == ("voice-model", "exo")
