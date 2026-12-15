"""Fork-only: the local desktop build/publish/pull path (hermes_cli.desktop_local_publish)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hermes_cli import desktop_local_publish as publish
from hermes_cli import desktop_prebuilt

HEAD = "a" * 40


def _fake_ditto(cmd, **kwargs):
    Path(cmd[-1]).write_bytes(b"zipbytes")
    return subprocess.CompletedProcess(cmd, 0)


def _app(tmp_path: Path) -> Path:
    app = tmp_path / "out" / "mac-arm64" / "Hermes.app"
    stamp = app / "Contents" / "Resources" / "install-stamp.json"
    stamp.parent.mkdir(parents=True)
    stamp.write_text(json.dumps({"commit": HEAD}), encoding="utf-8")
    return app


def test_requirement_is_the_ci_tcc_requirement():
    assert publish._requirement("com.nousresearch.hermes") == (
        'identifier "com.nousresearch.hermes" and anchor apple generic '
        "and certificate 1[field.1.2.840.113635.100.6.2.6] "
        "and certificate leaf[field.1.2.840.113635.100.6.1.13] "
        'and certificate leaf[subject.OU] = "486RRY789Y"'
    )


def test_package_names_asset_and_writes_manifest(tmp_path, monkeypatch):
    app = _app(tmp_path)
    monkeypatch.setattr(publish.subprocess, "run", _fake_ditto)
    zip_path, manifest = publish._package(app, tmp_path, HEAD)
    assert zip_path.name == f"Hermes-darwin-arm64-{HEAD[:12]}.zip"
    assert manifest["asset"] == zip_path.name
    assert manifest["commit"] == HEAD
    assert manifest["size"] == len(b"zipbytes")
    assert manifest["teamId"] == "486RRY789Y"
    assert len(manifest["sha256"]) == 64
    on_disk = json.loads((tmp_path / "desktop-ci.json").read_text(encoding="utf-8"))
    assert on_disk == manifest


def test_publish_uploads_zip_before_manifest_and_creates_missing_release(tmp_path, monkeypatch):
    asset = "Hermes-darwin-arm64-aaaaaaaaaaaa.zip"
    (tmp_path / asset).write_bytes(b"zip")
    (tmp_path / "desktop-ci.json").write_text("{}", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1 if "view" in cmd else 0)

    monkeypatch.setattr(publish.shutil, "which", lambda name: "/opt/homebrew/bin/gh")
    monkeypatch.setattr(publish.subprocess, "run", fake_run)

    publish._publish_release(tmp_path, {"asset": asset}, HEAD)

    assert calls[1][1:4] == ["release", "create", "desktop-ci"]
    uploads = [c for c in calls if "upload" in c]
    assert uploads[0][-4] == str(tmp_path / asset)
    assert uploads[1][-4] == str(tmp_path / "desktop-ci.json")
    assert "--clobber" in uploads[0]


def test_publish_local_refuses_non_macos(monkeypatch):
    monkeypatch.setattr(publish.sys, "platform", "linux")
    assert publish.publish_local_desktop() is False
    assert publish.can_publish_local(Path("/tmp")) is False


def test_update_skips_publishing_when_the_release_already_covers_head(tmp_path, monkeypatch):
    from hermes_cli import source_build

    monkeypatch.setattr(publish, "can_publish_local", lambda root: True)
    monkeypatch.setattr(desktop_prebuilt, "fetch_prebuilt_desktop", lambda d, r: Path("/x/Hermes"))
    monkeypatch.setattr(
        publish, "publish_local_desktop",
        lambda root: (_ for _ in ()).throw(AssertionError("publish must not run")),
    )
    assert source_build._publish_desktop_locally(tmp_path) is True


def test_update_publishes_locally_when_no_release_covers_head(tmp_path, monkeypatch):
    from hermes_cli import source_build

    calls: list[Path] = []
    monkeypatch.setattr(publish, "can_publish_local", lambda root: True)
    monkeypatch.setattr(desktop_prebuilt, "fetch_prebuilt_desktop", lambda d, r: None)
    monkeypatch.setattr(
        publish, "publish_local_desktop", lambda root: calls.append(root) or True
    )
    assert source_build._publish_desktop_locally(tmp_path) is True
    assert calls == [tmp_path]


def test_update_does_not_publish_when_the_host_cannot(tmp_path, monkeypatch):
    from hermes_cli import source_build

    monkeypatch.setattr(publish, "can_publish_local", lambda root: False)
    monkeypatch.setattr(
        desktop_prebuilt, "fetch_prebuilt_desktop",
        lambda d, r: (_ for _ in ()).throw(AssertionError("fetch must not run")),
    )
    assert source_build._publish_desktop_locally(tmp_path) is False


@pytest.mark.platforms("macos")
def test_publish_local_pulls_the_release_artifact_after_uploading(tmp_path, monkeypatch):
    desktop_dir = tmp_path / "apps" / "desktop"
    desktop_dir.mkdir(parents=True)
    events: list[str] = []
    manifest = {
        "commit": HEAD,
        "asset": f"Hermes-darwin-arm64-{HEAD[:12]}.zip",
        "sha256": "e" * 64,
        "size": 3,
        "teamId": "486RRY789Y",
    }

    monkeypatch.setattr(publish.sys, "platform", "darwin")
    monkeypatch.setattr(publish.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(desktop_prebuilt, "_head_commit", lambda root: HEAD)
    monkeypatch.setattr(desktop_prebuilt, "_git", lambda root, *args: "")
    monkeypatch.setattr(publish, "_identity_in_keychain", lambda identity: True)
    monkeypatch.setattr(publish, "_build_app", lambda root, out: _app(tmp_path / "tmp"))
    monkeypatch.setattr(desktop_prebuilt, "_stamp_commit", lambda app: HEAD)
    monkeypatch.setattr(publish, "_sign_app", lambda app, d, identity: events.append("sign"))
    monkeypatch.setattr(publish, "verify_developer_id", lambda app: True)
    monkeypatch.setattr(
        publish, "_package", lambda app, out, commit: (out / "x.zip", manifest)
    )
    monkeypatch.setattr(publish, "_publish_release", lambda out, m, commit: events.append("publish"))
    monkeypatch.setattr(publish, "_wait_for_manifest", lambda m: True)

    from hermes_cli import main_desktop

    monkeypatch.setattr(
        main_desktop, "_desktop_macos_local_signing_identity",
        lambda: "Developer ID Application: ADAM MICHAEL DURHAM (486RRY789Y)",
    )
    monkeypatch.setattr(
        main_desktop, "_refresh_installed_desktop_apps", lambda d: events.append("refresh")
    )
    force_seen: list[bool] = []

    def fake_fetch(d, project_root, *, force=False):
        force_seen.append(force)
        events.append("pull")
        return d / "release" / "mac-arm64" / "Hermes.app" / "Contents" / "MacOS" / "Hermes"

    monkeypatch.setattr(desktop_prebuilt, "fetch_prebuilt_desktop", fake_fetch)

    assert publish.publish_local_desktop(tmp_path) is True
    assert events == ["sign", "publish", "pull", "refresh"]
    assert force_seen == [True]
