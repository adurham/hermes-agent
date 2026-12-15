"""Fork-only: locally build, sign, publish and pull the macOS desktop app.

GitHub-hosted macOS runners were too contended to depend on, so the
fork's CI build workflow is gone. This module keeps the release contract
it published, now produced on the Mac itself:

1. build ``Hermes.app`` from the clean checkout at HEAD into a private output
   directory (never the live ``apps/desktop/release`` bundle),
2. sign it inside-out with ``desktop.macos_signing_identity`` through
   ``_desktop_macos_local_codesign`` — the same signer, entitlements and
   Developer ID TCC requirement the CI workflow used,
3. zip it as ``Hermes-darwin-arm64-<sha12>.zip``, write ``desktop-ci.json``
   (commit, asset, sha256, size, teamId, builtAt) and upload both to the
   rolling ``desktop-ci`` GitHub release (zip first, manifest last),
4. pull that published artifact back through
   ``hermes_cli.desktop_prebuilt.fetch_prebuilt_desktop(force=True)`` and
   refresh the installed ``/Applications/Hermes.app`` — so the app on the Mac
   is the verified GitHub release download, not the local build output.

Run from the Mac's logged-in session (the login keychain must be unlocked):

    hermes desktop --publish-local
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Optional

from hermes_cli import desktop_prebuilt

REPO = "adurham/hermes-agent"
TAG = "desktop-ci"
TITLE = "Desktop CI builds"
NOTES = "Rolling locally built, Developer-ID-signed Hermes.app builds for the Mac (fork-only)."
TEAM_ID = "486RRY789Y"
_MANIFEST = "desktop-ci.json"


def _requirement(bundle_id: str) -> str:
    return (
        f'identifier "{bundle_id}" and anchor apple generic '
        "and certificate 1[field.1.2.840.113635.100.6.2.6] "
        "and certificate leaf[field.1.2.840.113635.100.6.1.13] "
        f'and certificate leaf[subject.OU] = "{TEAM_ID}"'
    )


def verify_developer_id(app: Path) -> bool:
    """True when *app* satisfies the Developer ID requirement TCC evaluates for it."""
    bundle_id = desktop_prebuilt._bundle_id(app)
    if not bundle_id or not Path("/usr/bin/codesign").exists():
        return False
    verify = subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R",
         f"={_requirement(bundle_id)}", str(app)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, timeout=120,
    )
    if verify.returncode != 0:
        print(f"✗ codesign requirement failed: {verify.stderr.strip()[:400]}")
    return verify.returncode == 0


def _identity_in_keychain(identity: str) -> bool:
    try:
        out = subprocess.run(
            ["/usr/bin/security", "find-identity", "-v", "-p", "codesigning"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 0 and identity in out.stdout


def _build_app(project_root: Path, output_dir: Path) -> Path:
    """Build the unpacked macOS app into *output_dir* (unsigned by electron-builder).

    electron-builder is kept away from the keychain so no identity is picked on its
    own; ``_sign_app`` signs the result inside-out with the configured identity, the
    same way the old CI workflow did after its (keyless) build step.
    """
    from hermes_cli.source_build import prepare_source_dependencies, run_in_custody, source_build_env

    desktop_dir = project_root / "apps" / "desktop"
    env = source_build_env(os.environ, explicit=True)
    pnpm = shutil.which("pnpm", path=env["PATH"])
    if not pnpm:
        raise RuntimeError("pnpm was not found in the source build environment")
    prepare_source_dependencies(project_root, ("ui-tui", "web", "apps/desktop"), env=env, explicit=True)
    build_env = dict(env)
    for key in ("CSC_LINK", "CSC_KEY_PASSWORD", "APPLE_SIGNING_IDENTITY"):
        build_env.pop(key, None)
    build_env["CSC_IDENTITY_AUTO_DISCOVERY"] = "false"
    run_in_custody(project_root, [pnpm, "run", "build"], "Building desktop packaged app",
                   cwd=desktop_dir, env=build_env)
    run_in_custody(
        project_root,
        [pnpm, "run", "builder", "--dir", "--publish", "never",
         f"-c.directories.output={output_dir}"],
        "Packaging the desktop app", cwd=desktop_dir, env=build_env,
    )
    apps = sorted(output_dir.glob("mac*/Hermes.app"))
    if not apps:
        raise RuntimeError(f"electron-builder produced no Hermes.app under {output_dir}")
    return apps[0]


def _sign_app(app: Path, desktop_dir: Path, identity: str) -> None:
    from hermes_cli.main_desktop import _desktop_macos_local_codesign

    print(f"→ Signing {app} with {identity}")
    if not _desktop_macos_local_codesign(app, desktop_dir=desktop_dir, identity=identity):
        raise RuntimeError("codesign failed")


def _package(app: Path, out_dir: Path, commit: str) -> tuple[Path, dict]:
    asset = f"Hermes-darwin-arm64-{commit[:12]}.zip"
    zip_path = out_dir / asset
    subprocess.run(
        ["/usr/bin/ditto", "-c", "-k", "--keepParent", str(app), str(zip_path)],
        check=True, capture_output=True, timeout=600,
    )
    manifest = {
        "commit": commit,
        "asset": asset,
        "sha256": desktop_prebuilt._sha256(zip_path),
        "size": zip_path.stat().st_size,
        "teamId": TEAM_ID,
        "builtAt": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    (out_dir / _MANIFEST).write_text(
        json.dumps(manifest, separators=(",", ":")) + "\n", encoding="utf-8"
    )
    return zip_path, manifest


def _gh_binary() -> Optional[str]:
    found = shutil.which("gh")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/gh", "/usr/local/bin/gh"):
        if Path(candidate).is_file():
            return candidate
    return None


def _gh(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    gh = _gh_binary()
    if not gh:
        raise RuntimeError("the gh CLI is required to publish the desktop-ci release")
    return subprocess.run([gh, *args], check=check, timeout=600)


def can_publish_local(project_root: Path) -> bool:
    """True when this host can build/sign/publish: the fork's Apple Silicon Mac, logged-in
    session (signing identity in the unlocked login keychain), ``gh`` authenticated."""
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    remote = desktop_prebuilt._git(project_root, "remote", "get-url", "origin") or ""
    if REPO not in remote:
        return False
    from hermes_cli.main_desktop import _desktop_macos_local_signing_identity

    identity = _desktop_macos_local_signing_identity()
    if not identity or not _identity_in_keychain(identity):
        return False
    gh = _gh_binary()
    if not gh:
        return False
    try:
        auth = subprocess.run(
            [gh, "auth", "status"], capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return auth.returncode == 0


def _publish_release(out_dir: Path, manifest: dict, commit: str) -> None:
    gh = _gh_binary() or "gh"
    view = subprocess.run(
        [gh, "release", "view", TAG, "-R", REPO],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, timeout=120,
    )
    if view.returncode != 0:
        _gh("release", "create", TAG, "-R", REPO, "--target", commit, "--prerelease",
            "--title", TITLE, "--notes", NOTES)
    # Zip first, manifest last: a puller never sees a manifest for an absent asset.
    _gh("release", "upload", TAG, str(out_dir / manifest["asset"]), "--clobber", "-R", REPO)
    _gh("release", "upload", TAG, str(out_dir / _MANIFEST), "--clobber", "-R", REPO)


def _wait_for_manifest(manifest: dict, attempts: int = 6, delay: float = 5.0) -> bool:
    for attempt in range(1, attempts + 1):
        remote = desktop_prebuilt._fetch_manifest()
        if (remote and remote.get("commit") == manifest["commit"]
                and remote.get("sha256") == manifest["sha256"]
                and remote.get("asset") == manifest["asset"]
                and remote.get("size") == manifest["size"]):
            return True
        if attempt < attempts:
            time.sleep(delay)
    return False


def publish_local_desktop(project_root: Optional[Path] = None, *, identity: Optional[str] = None) -> bool:
    """Build, sign, publish to the desktop-ci release, then install that release artifact."""
    if sys.platform != "darwin" or platform.machine() != "arm64":
        print("✗ Local desktop publishing runs on an Apple Silicon Mac only")
        return False
    from hermes_cli.main_desktop import (
        _desktop_macos_local_signing_identity,
        _refresh_installed_desktop_apps,
    )

    if project_root is None:
        from hermes_cli.main import PROJECT_ROOT

        project_root = Path(PROJECT_ROOT)
    project_root = Path(project_root).resolve()
    desktop_dir = project_root / "apps" / "desktop"

    commit = desktop_prebuilt._head_commit(project_root)
    status = desktop_prebuilt._git(project_root, "status", "--porcelain", "--untracked-files=no")
    if commit is None or status is None or status:
        print("✗ The checkout must be clean at HEAD to publish a desktop build")
        return False

    identity = identity or _desktop_macos_local_signing_identity()
    if not identity:
        print("✗ desktop.macos_signing_identity is not configured; refusing an unsigned publish")
        return False
    if not _identity_in_keychain(identity):
        print(f"✗ Signing identity {identity!r} is not in the unlocked login keychain.")
        print("  Run this from the Mac's logged-in session, then retry.")
        return False

    try:
        with tempfile.TemporaryDirectory(prefix="hermes-desktop-publish-") as tmp:
            tmp_path = Path(tmp)
            app = _build_app(project_root, tmp_path / "out")
            if desktop_prebuilt._stamp_commit(app) != commit:
                print(f"✗ Built app stamp does not match HEAD ({commit[:12]}); not publishing")
                return False
            _sign_app(app, desktop_dir, identity)
            if not verify_developer_id(app):
                print("✗ Signed app does not satisfy the Developer ID requirement; not publishing")
                return False
            _zip_path, manifest = _package(app, tmp_path, commit)
            print(json.dumps(manifest, indent=2))
            _publish_release(tmp_path, manifest, commit)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"✗ Desktop publish failed: {exc}")
        return False

    if not _wait_for_manifest(manifest):
        print("✗ The published desktop-ci manifest did not become visible")
        return False
    exe = desktop_prebuilt.fetch_prebuilt_desktop(desktop_dir, project_root, force=True)
    if exe is None:
        print("✗ The published desktop-ci artifact did not verify on pull")
        return False
    _refresh_installed_desktop_apps(desktop_dir)
    print(f"✓ The released Hermes.app ({commit[:12]}) from {REPO}/releases/tag/{TAG} is staged at {exe}")
    return True
