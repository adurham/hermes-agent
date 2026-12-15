"""Fork-only: the CI-built signed desktop app fetch (hermes_cli.desktop_prebuilt)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from hermes_cli import desktop_prebuilt
from hermes_cli import main_desktop


def _write_stamp(app: Path, commit: str) -> None:
    stamp = app / "Contents" / "Resources" / "install-stamp.json"
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(f'{{"commit": "{commit}"}}', encoding="utf-8")


def _live_app(desktop_dir: Path, commit: str) -> Path:
    app = desktop_dir / "release" / "mac-arm64" / "Hermes.app"
    exe = app / "Contents" / "MacOS" / "Hermes"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_text("", encoding="utf-8")
    _write_stamp(app, commit)
    return exe


def _patch_macos(monkeypatch, head: str) -> None:
    monkeypatch.setattr(desktop_prebuilt, "_is_macos", lambda: True)
    monkeypatch.setattr(desktop_prebuilt, "_head_commit", lambda root: head)


def test_non_macos_is_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_prebuilt, "_is_macos", lambda: False)
    assert desktop_prebuilt.fetch_prebuilt_desktop(tmp_path / "apps" / "desktop", tmp_path) is None


def test_dirty_or_unknown_head_skips_prebuilt(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_prebuilt, "_is_macos", lambda: True)
    monkeypatch.setattr(desktop_prebuilt, "_head_commit", lambda root: None)
    assert desktop_prebuilt.fetch_prebuilt_desktop(tmp_path / "apps" / "desktop", tmp_path) is None


def test_manifest_commit_mismatch_skips_download(tmp_path, monkeypatch):
    commit = "a" * 40
    desktop_dir = tmp_path / "apps" / "desktop"
    _patch_macos(monkeypatch, commit)
    monkeypatch.setattr(desktop_prebuilt, "_fetch_manifest", lambda: {"commit": "b" * 40, "sha256": "c" * 64})

    def fail_download(*args, **kwargs):
        raise AssertionError("download must not run for another commit")

    monkeypatch.setattr(desktop_prebuilt, "_download", fail_download)
    assert desktop_prebuilt.fetch_prebuilt_desktop(desktop_dir, tmp_path) is None


def test_installed_app_matching_head_is_reused_without_fetch(tmp_path, monkeypatch):
    commit = "c" * 40
    desktop_dir = tmp_path / "apps" / "desktop"
    exe = _live_app(desktop_dir, commit)
    _patch_macos(monkeypatch, commit)
    monkeypatch.setattr(desktop_prebuilt, "_codesign_team_ok", lambda app: True)
    monkeypatch.setattr(
        desktop_prebuilt, "_fetch_manifest",
        lambda: (_ for _ in ()).throw(AssertionError("manifest must not be fetched again")),
    )

    assert desktop_prebuilt.fetch_prebuilt_desktop(desktop_dir, tmp_path) == exe


def test_verified_archive_is_unpacked_and_promoted(tmp_path, monkeypatch):
    commit = "d" * 40
    desktop_dir = tmp_path / "apps" / "desktop"
    staging = desktop_dir / ".staging-prebuilt"
    promoted: list[Path] = []

    _patch_macos(monkeypatch, commit)
    monkeypatch.setattr(
        desktop_prebuilt, "_fetch_manifest",
        lambda: {"commit": commit, "sha256": "e" * 64, "asset": "Hermes-darwin-arm64.zip"},
    )
    monkeypatch.setattr(desktop_prebuilt, "_download", lambda url, dest, timeout: dest.write_bytes(b"zip"))
    monkeypatch.setattr(desktop_prebuilt, "_sha256", lambda path: "e" * 64)
    monkeypatch.setattr(desktop_prebuilt, "_codesign_team_ok", lambda app: True)
    monkeypatch.setattr(desktop_prebuilt, "_stamp_commit", lambda app: commit)
    monkeypatch.setattr(main_desktop, "_desktop_staging_dir", lambda d: staging)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["/usr/bin/ditto", "-x", "-k"]:
            target = Path(cmd[4])
            app = target / "Hermes.app"
            (app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
            (app / "Contents" / "MacOS" / "Hermes").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(desktop_prebuilt.subprocess, "run", fake_run)

    def fake_promote(d, staged):
        promoted.append(staged)
        return d / "release" / "mac-arm64" / "Hermes.app" / "Contents" / "MacOS" / "Hermes"

    monkeypatch.setattr(main_desktop, "_promote_staged_desktop_app", fake_promote)

    result = desktop_prebuilt.fetch_prebuilt_desktop(desktop_dir, tmp_path)
    assert result is not None and result.name == "Hermes"
    assert promoted == [staging]
