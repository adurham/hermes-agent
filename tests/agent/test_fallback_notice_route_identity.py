"""The model-fallback chat notice: same-route retries stay quiet, named entries are named.

A fallback entry that lands on the same model + endpoint as the request that just failed is a
retry, not a provider switch: the user has nothing to act on, so no chat notice is shown (log
only) and no fallback provenance is recorded (so no "Primary model restored" follows either).
A named ``providers:`` entry resolves to the bare billing-class label "custom" at runtime; the
notice must print the entry's own name instead.
"""

from unittest.mock import MagicMock, patch

from run_agent import AIAgent
from agent.error_classifier import FailoverReason


def _make_agent(*, model: str, provider: str, base_url: str, fallback_model):
    with (
        patch("tools.schemas.get_tool_definitions", return_value=[]),
        patch("tools.schemas.check_toolset_requirements", return_value={}),
        patch("agent.process_bootstrap.OpenAI"),
        patch("agent.context_compressor.get_model_context_length", return_value=200_000),
        patch("agent.anthropic_adapter.build_anthropic_client", return_value=MagicMock()),
    ):
        agent = AIAgent(
            model=model,
            api_key="test-key-12345678",
            base_url=base_url,
            provider=provider,
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            enabled_toolsets=[],
            fallback_model=fallback_model,
        )
        agent.client = MagicMock()
    agent.compression_enabled = False
    return agent


def _mock_client(base_url: str):
    client = MagicMock()
    client.api_key = "fallback-key-1234"
    client.base_url = base_url
    return client


def _shown(agent):
    shown = []
    agent.status_callback = lambda kind, text, origin=None: shown.append((kind, str(text)))
    return shown


def test_same_model_and_endpoint_retry_shows_no_switch_notice():
    agent = _make_agent(
        model="deepseek-v4.1-flash:1214", provider="custom", base_url="https://ollama.com/v1",
        fallback_model=[{"provider": "ollama-cloud-team", "model": "deepseek-v4.1-flash:1214"}],
    )
    agent.requested_provider = "ollama-cloud-team"
    shown = _shown(agent)
    with patch("agent.auxiliary_client.resolve_provider_client",
               return_value=(_mock_client("https://ollama.com/v1"), "deepseek-v4.1-flash:1214")):
        assert agent._try_activate_fallback(reason=FailoverReason.timeout) is True
    assert shown == []
    assert not getattr(agent, "_provider_fallback_active", False)
    assert agent.base_url == "https://ollama.com/v1"
    assert agent.model == "deepseek-v4.1-flash:1214"


def test_different_route_notice_names_the_entry_not_custom():
    agent = _make_agent(
        model="deepseek-v4.1-flash:1214", provider="custom", base_url="https://ollama.com/v1",
        fallback_model=[{"provider": "ollama-cloud-team", "model": "deepseek-v4.1-flash:other"}],
    )
    agent.requested_provider = "ollama-cloud-team"
    shown = _shown(agent)
    with patch("agent.auxiliary_client.resolve_provider_client",
               return_value=(_mock_client("https://ollama.com/v1"), "deepseek-v4.1-flash:other")):
        assert agent._try_activate_fallback(reason=FailoverReason.timeout) is True
    notices = [text for _, text in shown if "Model fallback" in text]
    assert len(notices) == 1
    assert "via ollama-cloud-team could not respond" in notices[0]
    assert "via custom" not in notices[0]
    assert "using deepseek-v4.1-flash:other via ollama-cloud-team" in notices[0]
    assert agent._provider_fallback_active is True
