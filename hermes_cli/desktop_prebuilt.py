"""Fork-only: pull the GitHub-Actions-built, Developer-ID-signed Hermes.app for HEAD.

``.github/workflows/fork-desktop-signed.yml`` builds the macOS desktop app on a
GitHub-hosted arm64 runner, signs it with the Developer ID certificate in the
repository secrets (``CSC_LINK`` / ``CSC_KEY_PASSWORD``), and publishes
``Hermes-darwin-arm64.zip`` plus ``desktop-ci.json`` (commit, sha256, team) to
the rolling ``desktop-ci`` release.

``build_prepared_desktop`` asks :func:`fetch_prebuilt_desktop` before building
locally: when the manifest names this checkout's HEAD and the download verifies
(sha256, strict codesign, Team ID, baked install stamp), the app is promoted
through the normal stage-and-swap path, so no local compile or keychain signing
is needed. Any miss returns ``None`` and the existing local build runs.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

_RELEASE_URL = "https://github.com/adurham/hermes-agent/releases/download/desktop-ci"
_ASSET = "Hermes-darwin-arm64.zip"
_MANIFEST = "desktop-ci.json"
_TEAM_ID = "486RRY789Y"
_USER_AGENT = "hermes-desktop-prebuilt"


def _is_macos() -> bool:
    return sys.platform == "darwin"


def _log(message: str) -> None:
    print(f"  → {message}")


def _git(project_root: Path, *args: str) -> Optional[str]:
    try:
        out = subprocess.run(
            ["git", "-C", str(project_root), *args], capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def _head_commit(project_root: Path) -> Optional[str]:
    commit = _git(project_root, "rev-parse", "HEAD")
    if not commit or len(commit) != 40:
        return None
    status = _git(project_root, "status", "--porcelain", "--untracked-files=no")
    # A dirty checkout has local desktop edits the CI artifact cannot carry.
    return commit if status == "" else None


def _download(url: str, dest: Path, timeout: float) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response, open(dest, "wb") as fh:
        shutil.copyfileobj(response, fh, length=1024 * 1024)


def _fetch_manifest(timeout: float = 15.0) -> Optional[dict]:
    try:
        with urllib.request.urlopen(
            urllib.request.Request(f"{_RELEASE_URL}/{_MANIFEST}", headers={"User-Agent": _USER_AGENT}),
            timeout=timeout,
        ) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, TimeoutError):
        return None
    return data if isinstance(data, dict) else None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _codesign_team_ok(app: Path) -> bool:
    """True when *app* passes strict verification and is signed by the Developer ID team."""
    if not Path("/usr/bin/codesign").exists():
        return False
    verify = subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)],
        capture_output=True, check=False, timeout=60,
    )
    if verify.returncode != 0:
        return False
    info = subprocess.run(
        ["/usr/bin/codesign", "-dv", str(app)], capture_output=True, text=True,
        encoding="utf-8", errors="replace", check=False, timeout=30,
    )
    output = f"{info.stdout}\n{info.stderr}"
    return info.returncode == 0 and f"TeamIdentifier={_TEAM_ID}" in output


def _stamp_commit(app: Path) -> Optional[str]:
    stamp = app / "Contents" / "Resources" / "install-stamp.json"
    try:
        data = json.loads(stamp.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    commit = data.get("commit") if isinstance(data, dict) else None
    return commit if isinstance(commit, str) else None


def _installed_app(desktop_dir: Path) -> Optional[Path]:
    """release/<platform>-unpacked/Hermes.app (or the mac mac-arm64/Hermes.app) currently live."""
    candidates = list((desktop_dir / "release").glob("mac*/Hermes.app"))
    return candidates[0] if candidates else None


def fetch_prebuilt_desktop(desktop_dir: Path, project_root: Path) -> Optional[Path]:
    """Install the CI-built, signed Hermes.app for HEAD into ``desktop_dir/release``.

    Returns the live packaged executable when an app is (already) in place, or ``None``
    when no verified CI build matches this checkout and the local build should run.
    """
    if not _is_macos():
        return None
    commit = _head_commit(project_root)
    if commit is None:
        return None

    from hermes_cli.main_desktop import _desktop_staging_dir, _promote_staged_desktop_app

    # A prebuilt app that already matches HEAD is reused without re-downloading: the
    # CI receipt's recorded host paths make the freshness check read "stale" after a
    # cross-machine install, and this keeps `hermes desktop` from re-fetching each launch.
    live = _installed_app(desktop_dir)
    if live is not None and _stamp_commit(live) == commit and _codesign_team_ok(live):
        exe = live / "Contents" / "MacOS" / "Hermes"
        return exe if exe.is_file() else None

    manifest = _fetch_manifest()
    if not manifest or manifest.get("commit") != commit:
        _log("No CI desktop build for this commit; building locally")
        return None
    expected_sha = manifest.get("sha256")
    if not isinstance(expected_sha, str) or len(expected_sha) != 64:
        return None

    _log(f"Downloading the CI-signed Hermes.app for {commit[:12]}…")
    with tempfile.TemporaryDirectory(prefix="hermes-prebuilt-") as tmp:
        archive = Path(tmp) / _ASSET
        try:
            _download(f"{_RELEASE_URL}/{_ASSET}", archive, timeout=600.0)
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            _log(f"CI desktop download failed ({exc}); building locally")
            return None
        if _sha256(archive) != expected_sha:
            _log("CI desktop archive failed its sha256 check; building locally")
            return None

        staging = _desktop_staging_dir(desktop_dir)
        target = staging / "mac-arm64"
        target.mkdir(parents=True, exist_ok=True)
        unpack = subprocess.run(
            ["/usr/bin/ditto", "-x", "-k", str(archive), str(target)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=600,
        )
        app = target / "Hermes.app"
        if unpack.returncode != 0 or not app.is_dir():
            _log(f"CI desktop archive did not unpack ({unpack.stderr.strip()[:200]}); building locally")
            shutil.rmtree(staging, ignore_errors=True)
            return None
        if not _codesign_team_ok(app) or _stamp_commit(app) != commit:
            _log("CI desktop archive failed its signature/stamp check; building locally")
            shutil.rmtree(staging, ignore_errors=True)
            return None
        # A promotion refusal (signature/swap) falls back to the local build.
        try:
            packaged = _promote_staged_desktop_app(desktop_dir, staging)
        except Exception as exc:  # health: allow BLE001 -- any promotion refusal must fall back to the local build
            _log(f"CI desktop promotion refused ({exc}); building locally")
            shutil.rmtree(staging, ignore_errors=True)
            return None
    _log(f"Installed the CI-built, Developer-ID-signed Hermes.app for {commit[:12]}")
    return packaged
