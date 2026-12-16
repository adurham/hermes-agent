"""The sealed-payload probe must read a refused real-home manifest as "not a payload"."""

from pathlib import Path

from pm import environments


def test_payload_manifest_treats_a_refused_real_home_probe_as_absent(monkeypatch, tmp_path):
    root = tmp_path / "checkout"
    root.mkdir()
    manifest = root.parent / "manifest.json"
    manifest.write_text('{"repo": "x"}', encoding="utf-8")
    real_read_text = Path.read_text

    def refuse(self, *args, **kwargs):
        if self == manifest:
            raise AssertionError("TEST BUG: file I/O against the REAL hermes home")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", refuse)

    assert environments._payload_manifest(root) is None
