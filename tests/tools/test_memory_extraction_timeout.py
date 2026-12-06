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
        "model": None, "provider": None, "timeout": 30, "timeout_per_turn": 30,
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
