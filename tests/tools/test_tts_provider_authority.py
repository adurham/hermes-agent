"""Tests for config-authoritative TTS provider selection (#90109).

``tts.provider`` in config.yaml is the only backend selector: the
model-facing ``text_to_speech`` schema must not advertise a per-call
``provider`` override, and a ``provider`` arg in the tool call is dropped
instead of rerouting speech to another vendor.
"""

import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def _fake_key(tag: str) -> str:
    return "-".join(("tts", tag, "test", "key"))


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in ("OPENAI_API_KEY", "HERMES_SESSION_PLATFORM"):
        monkeypatch.delenv(key, raising=False)


class _OpenaiBackendStub:
    """Patch set that routes the configured ``openai`` provider through a
    mocked OpenAI client writing a tiny MP3 payload (same shape as
    tests/tools/test_tts_instructions.py)."""

    def __init__(self):
        self.mock_client = MagicMock()

        def fake_stream(path):
            Path(path).write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00")

        response = MagicMock()
        response.stream_to_file.side_effect = fake_stream
        self.mock_client.audio.speech.create.return_value = response

        mock_cls = MagicMock(return_value=self.mock_client)
        self.xai_patch = patch("tools.tts_tool._generate_xai_tts")
        self.xai_generator = self.xai_patch.start()
        self._patches = [
            patch("tools.tts_tool._import_openai_client", return_value=mock_cls),
            patch(
                "speech.synthesis.openai_compatible._resolve_openai_audio_client_config",
                return_value=(_fake_key("openai"), None, False),
            ),
            patch(
                "tools.tts_tool._load_tts_config",
                return_value={"provider": "openai"},
            ),
        ]
        for p in self._patches:
            p.start()

    def stop(self):
        for p in self._patches:
            p.stop()
        self.xai_patch.stop()


@pytest.fixture
def openai_backend():
    stub = _OpenaiBackendStub()
    yield stub
    stub.stop()


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

class TestSchema:
    def test_schema_does_not_advertise_provider(self):
        from tools.tts_tool import TTS_SCHEMA
        props = TTS_SCHEMA["parameters"]["properties"]
        assert "provider" not in props, (
            "The model-facing text_to_speech schema must not advertise a "
            "provider override: tts.provider in config.yaml is the only "
            "backend selector (#90109)."
        )


# ---------------------------------------------------------------------------
# Registered handler (the model-args path)
# ---------------------------------------------------------------------------

class TestRegisteredHandler:
    def test_handler_does_not_forward_provider_arg(
        self, tmp_path, monkeypatch, openai_backend
    ):
        """Even if a model (or a leaked platform hint) sends provider= in
        its tool args, the registered handler must not forward it."""
        from tools.registry import registry

        entry = registry.get_entry("text_to_speech")
        assert entry is not None
        result = json.loads(
            entry.handler(
                {
                    "text": "Hello world",
                    "output_path": str(tmp_path / "out.mp3"),
                    "provider": "xai",
                }
            )
        )
        assert result.get("success") is True
        assert result.get("provider") == "openai"
        openai_backend.xai_generator.assert_not_called()


# ---------------------------------------------------------------------------
# Trusted per-call provider (fork-only: desktop pet voice via /api/audio/speak)
# ---------------------------------------------------------------------------

class TestTrustedProvider:
    """``_trusted_provider`` is the dashboard route's owner-selected voice
    (``display.pet.voice_provider``). It must actually route to that backend,
    while the public ``provider`` arg keeps the #90109 ignore rule."""

    @staticmethod
    def _xai_writes_audio(openai_backend):
        def fake_xai(text, output_path, tts_config, *a, **kw):
            Path(output_path).write_bytes(b"ID3\x03\x00\x00\x00\x00\x00\x00")
            return output_path

        openai_backend.xai_generator.side_effect = fake_xai

    def test_trusted_provider_routes_to_requested_backend(
        self, tmp_path, openai_backend, caplog
    ):
        from tools.tts_tool import text_to_speech_tool

        self._xai_writes_audio(openai_backend)
        with caplog.at_level(logging.WARNING, logger="tools.tts_tool"):
            result = json.loads(
                text_to_speech_tool(
                    "Hello world",
                    output_path=str(tmp_path / "out.mp3"),
                    _trusted_provider="xai",
                )
            )
        assert result.get("success") is True, result
        assert result.get("provider") == "xai"
        openai_backend.xai_generator.assert_called_once()
        openai_backend.mock_client.audio.speech.create.assert_not_called()
        assert not any(
            "Ignoring per-call TTS provider override" in rec.message
            for rec in caplog.records
        )

    def test_trusted_provider_does_not_mutate_cached_config(
        self, tmp_path, openai_backend
    ):
        from tools import tts_tool

        self._xai_writes_audio(openai_backend)
        cfg = tts_tool._load_tts_config()
        tts_tool.text_to_speech_tool(
            "Hello world", output_path=str(tmp_path / "out.mp3"),
            _trusted_provider="xai",
        )
        assert cfg == {"provider": "openai"}
        # A following default call still uses the configured backend.
        result = json.loads(
            tts_tool.text_to_speech_tool(
                "Hello again", output_path=str(tmp_path / "out2.mp3"))
        )
        assert result.get("provider") == "openai"

    @pytest.mark.parametrize("blank", [None, "", "   "])
    def test_blank_trusted_provider_uses_configured(
        self, tmp_path, openai_backend, blank
    ):
        from tools.tts_tool import text_to_speech_tool

        result = json.loads(
            text_to_speech_tool(
                "Hello world", output_path=str(tmp_path / "out.mp3"),
                _trusted_provider=blank,
            )
        )
        assert result.get("provider") == "openai"
        openai_backend.xai_generator.assert_not_called()

    def test_model_handler_cannot_reach_trusted_kwarg(
        self, tmp_path, openai_backend
    ):
        """Model tool args named like the trusted kwarg are not forwarded,
        and the schema does not advertise it."""
        from tools.registry import registry
        from tools.tts_tool import TTS_SCHEMA

        assert "_trusted_provider" not in TTS_SCHEMA["parameters"]["properties"]
        entry = registry.get_entry("text_to_speech")
        result = json.loads(
            entry.handler(
                {
                    "text": "Hello world",
                    "output_path": str(tmp_path / "out.mp3"),
                    "_trusted_provider": "xai",
                    "provider": "xai",
                }
            )
        )
        assert result.get("provider") == "openai"
        openai_backend.xai_generator.assert_not_called()
