"""Fork-only: the CI-built signed desktop app fetch (hermes_cli.desktop_prebuilt)."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

from hermes_cli import desktop_prebuilt
from hermes_cli import main_desktop

HEAD = "a" * 40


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


def _patch_host(monkeypatch, head: Optional[str] = HEAD) -> None:
    monkeypatch.setattr(desktop_prebuilt, "_is_macos", lambda: True)
    monkeypatch.setattr(desktop_prebuilt, "_is_arm64", lambda: True)
    monkeypatch.setattr(desktop_prebuilt, "_head_commit", lambda root: head)
    monkeypatch.setattr(desktop_prebuilt, "_inputs_dirty", lambda root: False)


def test_non_macos_is_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_prebuilt, "_is_macos", lambda: False)
    assert desktop_prebuilt.fetch_prebuilt_desktop(tmp_path / "apps" / "desktop", tmp_path) is None


def test_non_arm64_is_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(desktop_prebuilt, "_is_macos", lambda: True)
    monkeypatch.setattr(desktop_prebuilt, "_is_arm64", lambda: False)
    assert desktop_prebuilt.fetch_prebuilt_desktop(tmp_path / "apps" / "desktop", tmp_path) is None


def test_dirty_inputs_or_unknown_head_skips_prebuilt(tmp_path, monkeypatch):
    _patch_host(monkeypatch)
    monkeypatch.setattr(desktop_prebuilt, "_inputs_dirty", lambda root: True)
    assert desktop_prebuilt.fetch_prebuilt_desktop(tmp_path / "apps" / "desktop", tmp_path) is None
    _patch_host(monkeypatch, head=None)
    assert desktop_prebuilt.fetch_prebuilt_desktop(tmp_path / "apps" / "desktop", tmp_path) is None


def test_manifest_commit_not_covering_head_skips_download(tmp_path, monkeypatch):
    desktop_dir = tmp_path / "apps" / "desktop"
    _patch_host(monkeypatch)
    monkeypatch.setattr(
        desktop_prebuilt, "_fetch_manifest", lambda: {"commit": "b" * 40, "sha256": "c" * 64}
    )
    monkeypatch.setattr(desktop_prebuilt, "_covers", lambda root, commit: False)

    def fail_download(*args, **kwargs):
        raise AssertionError("download must not run for an uncovered commit")

    monkeypatch.setattr(desktop_prebuilt, "_download", fail_download)
    assert desktop_prebuilt.fetch_prebuilt_desktop(desktop_dir, tmp_path) is None


def test_installed_app_covering_head_is_reused_without_fetch(tmp_path, monkeypatch):
    desktop_dir = tmp_path / "apps" / "desktop"
    exe = _live_app(desktop_dir, "c" * 40)
    _patch_host(monkeypatch)
    monkeypatch.setattr(desktop_prebuilt, "_covers", lambda root, commit: True)
    monkeypatch.setattr(desktop_prebuilt, "_requirement_ok", lambda app: True)
    monkeypatch.setattr(
        desktop_prebuilt, "_fetch_manifest",
        lambda: (_ for _ in ()).throw(AssertionError("manifest must not be fetched again")),
    )

    assert desktop_prebuilt.fetch_prebuilt_desktop(desktop_dir, tmp_path) == exe


def test_rejects_unsafe_asset_name(tmp_path, monkeypatch):
    desktop_dir = tmp_path / "apps" / "desktop"
    _patch_host(monkeypatch)
    monkeypatch.setattr(desktop_prebuilt, "_covers", lambda root, commit: True)
    monkeypatch.setattr(
        desktop_prebuilt, "_fetch_manifest",
        lambda: {"commit": HEAD, "sha256": "e" * 64, "size": 3, "asset": "../../evil.zip"},
    )
    monkeypatch.setattr(
        desktop_prebuilt, "_download",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("bad asset must not download")),
    )
    assert desktop_prebuilt.fetch_prebuilt_desktop(desktop_dir, tmp_path) is None


def test_verified_archive_is_unpacked_and_promoted(tmp_path, monkeypatch):
    desktop_dir = tmp_path / "apps" / "desktop"
    staging = desktop_dir / ".staging-prebuilt"
    promoted: list[Path] = []
    asset = f"Hermes-darwin-arm64-{HEAD[:12]}.zip"

    _patch_host(monkeypatch)
    monkeypatch.setattr(desktop_prebuilt, "_covers", lambda root, commit: True)
    monkeypatch.setattr(
        desktop_prebuilt, "_fetch_manifest",
        lambda: {"commit": HEAD, "sha256": "e" * 64, "size": 3, "asset": asset},
    )
    monkeypatch.setattr(
        desktop_prebuilt, "_download",
        lambda url, dest, timeout, max_bytes: dest.write_bytes(b"zip"),
    )
    monkeypatch.setattr(desktop_prebuilt, "_sha256", lambda path: "e" * 64)
    monkeypatch.setattr(desktop_prebuilt, "_requirement_ok", lambda app: True)
    monkeypatch.setattr(desktop_prebuilt, "_stamp_commit", lambda app: HEAD)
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


def test_force_downloads_even_when_live_app_covers_head(tmp_path, monkeypatch):
    desktop_dir = tmp_path / "apps" / "desktop"
    staging = desktop_dir / ".staging-prebuilt"
    asset = f"Hermes-darwin-arm64-{HEAD[:12]}.zip"
    _live_app(desktop_dir, HEAD)
    _patch_host(monkeypatch)
    monkeypatch.setattr(desktop_prebuilt, "_covers", lambda root, commit: True)
    monkeypatch.setattr(
        desktop_prebuilt, "_fetch_manifest",
        lambda: {"commit": HEAD, "sha256": "e" * 64, "size": 3, "asset": asset},
    )
    downloaded: list[str] = []

    def fake_download(url, dest, timeout, max_bytes):
        downloaded.append(url)
        dest.write_bytes(b"zip")

    monkeypatch.setattr(desktop_prebuilt, "_download", fake_download)
    monkeypatch.setattr(desktop_prebuilt, "_sha256", lambda path: "e" * 64)
    monkeypatch.setattr(desktop_prebuilt, "_requirement_ok", lambda app: True)
    monkeypatch.setattr(desktop_prebuilt, "_stamp_commit", lambda app: HEAD)
    monkeypatch.setattr(main_desktop, "_desktop_staging_dir", lambda d: staging)

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["/usr/bin/ditto", "-x", "-k"]:
            target = Path(cmd[4])
            app = target / "Hermes.app"
            (app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
            (app / "Contents" / "MacOS" / "Hermes").write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(desktop_prebuilt.subprocess, "run", fake_run)
    monkeypatch.setattr(
        main_desktop, "_promote_staged_desktop_app",
        lambda d, staged: d / "release" / "mac-arm64" / "Hermes.app" / "Contents" / "MacOS" / "Hermes",
    )

    result = desktop_prebuilt.fetch_prebuilt_desktop(desktop_dir, tmp_path, force=True)
    assert result is not None
    assert len(downloaded) == 1
