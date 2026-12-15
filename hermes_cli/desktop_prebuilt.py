"""Fork-only: pull the locally built, Developer-ID-signed Hermes.app.

``hermes desktop --publish-local`` (``hermes_cli/desktop_local_publish.py``)
builds the macOS desktop app on the Mac, signs it with the Developer ID
certificate, and publishes a content-addressed
``Hermes-darwin-arm64-<sha12>.zip`` plus ``desktop-ci.json`` (commit, asset,
sha256, size, team) to the rolling ``desktop-ci`` release.

``build_prepared_desktop`` asks :func:`fetch_prebuilt_desktop` before building
locally. A manifest names a commit whose desktop inputs are identical to HEAD
(same commit, or an ancestor with no diff in :data:`_DESKTOP_INPUT_PATHS`), the
download verifies (size, sha256, the TCC-equivalent Developer ID requirement,
baked install stamp) and the app is promoted through the normal stage-and-swap
path. Any miss returns ``None`` and the existing local build runs.
"""
from __future__ import annotations

import hashlib
import json
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

_RELEASE_URL = "https://github.com/adurham/hermes-agent/releases/download/desktop-ci"
_MANIFEST = "desktop-ci.json"
_TEAM_ID = "486RRY789Y"
_USER_AGENT = "hermes-desktop-prebuilt"
_ASSET_RE = re.compile(r"Hermes-darwin-arm64(?:-[0-9a-f]{12})?\.zip")
_SHA_RE = re.compile(r"[0-9a-f]{40}")
# The desktop product's build inputs (kept in sync with scripts/build/freshness.mjs
# productInputs('desktop') and the workflow's push paths).
_DESKTOP_INPUT_PATHS = (
    "apps/desktop", "apps/shared", "package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml",
    ".npmrc", "pm/lock.json", "scripts/build", "scripts/generate-icons.mjs",
    "scripts/generate_icons.py", "assets", "pyproject.toml", "uv.lock",
)


def _is_macos() -> bool:
    return sys.platform == "darwin"


def _is_arm64() -> bool:
    return platform.machine() == "arm64"


def _log(message: str) -> None:
    print(f"  → {message}")


def _git_rc(project_root: Path, *args: str) -> Optional[int]:
    try:
        out = subprocess.run(
            ["git", "-C", str(project_root), *args], capture_output=True, check=False, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.returncode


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
    return commit if commit and _SHA_RE.fullmatch(commit) else None


def _inputs_dirty(project_root: Path) -> bool:
    """Tracked local changes under the desktop inputs (untracked files ignored)."""
    status = _git(project_root, "status", "--porcelain", "--untracked-files=no", "--", *_DESKTOP_INPUT_PATHS)
    return status is None or status != ""


def _covers(project_root: Path, built_commit: str) -> bool:
    """True when *built_commit* is HEAD or an ancestor with identical desktop inputs."""
    if not isinstance(built_commit, str) or not _SHA_RE.fullmatch(built_commit):
        return False
    if _git_rc(project_root, "cat-file", "-e", f"{built_commit}^{{commit}}") != 0:
        return False
    if _git_rc(project_root, "merge-base", "--is-ancestor", built_commit, "HEAD") != 0:
        return False
    return _git_rc(project_root, "diff", "--quiet", built_commit, "HEAD", "--", *_DESKTOP_INPUT_PATHS) == 0


def _download(url: str, dest: Path, timeout: float, max_bytes: int) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    received = 0
    with urllib.request.urlopen(request, timeout=timeout) as response, open(dest, "wb") as fh:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            received += len(chunk)
            if received > max_bytes:
                raise ValueError("download exceeds the manifest size")
            fh.write(chunk)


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


def _bundle_id(app: Path) -> Optional[str]:
    try:
        info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
    except (OSError, ValueError):
        return None
    bundle_id = info.get("CFBundleIdentifier") if isinstance(info, dict) else None
    return bundle_id if isinstance(bundle_id, str) and bundle_id else None


def _requirement_ok(app: Path) -> bool:
    """Verify *app* against the Developer ID requirement macOS TCC evaluates for it."""
    bundle_id = _bundle_id(app)
    if not bundle_id or not Path("/usr/bin/codesign").exists():
        return False
    requirement = (
        f'identifier "{bundle_id}" and anchor apple generic '
        "and certificate 1[field.1.2.840.113635.100.6.2.6] "
        "and certificate leaf[field.1.2.840.113635.100.6.1.13] "
        f'and certificate leaf[subject.OU] = "{_TEAM_ID}"'
    )
    try:
        verify = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", f"={requirement}", str(app)],
            capture_output=True, check=False, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return verify.returncode == 0


def _stamp_commit(app: Path) -> Optional[str]:
    stamp = app / "Contents" / "Resources" / "install-stamp.json"
    try:
        data = json.loads(stamp.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    commit = data.get("commit") if isinstance(data, dict) else None
    return commit if isinstance(commit, str) else None


def _installed_app(desktop_dir: Path) -> Optional[Path]:
    """The live unpacked app under release/ (mac arm64 layout)."""
    candidates = list((desktop_dir / "release").glob("mac*/Hermes.app"))
    return candidates[0] if candidates else None


def fetch_prebuilt_desktop(
    desktop_dir: Path, project_root: Path, *, force: bool = False,
) -> Optional[Path]:
    """Install the published, signed Hermes.app matching HEAD into ``desktop_dir/release``.

    Returns the live packaged executable when an app is (already) in place, or ``None``
    when no verified release build covers this checkout and the local build should run.
    ``force`` skips the reuse of the on-disk app, so the published release artifact is
    downloaded and verified even when the live app's stamp already covers HEAD.
    """
    if not _is_macos() or not _is_arm64():
        return None
    commit = _head_commit(project_root)
    if commit is None or _inputs_dirty(project_root):
        return None

    from hermes_cli.main_desktop import _desktop_staging_dir, _promote_staged_desktop_app

    # A prebuilt app whose stamp covers HEAD is reused without re-downloading: the
    # CI receipt's recorded host paths make the freshness check read "stale" after a
    # cross-machine install, and this keeps `hermes desktop` from re-fetching each launch.
    live = _installed_app(desktop_dir)
    if not force and live is not None:
        built = _stamp_commit(live)
        if built and _covers(project_root, built) and _requirement_ok(live):
            exe = live / "Contents" / "MacOS" / "Hermes"
            return exe if exe.is_file() else None

    manifest = _fetch_manifest()
    if not manifest:
        _log("No CI desktop manifest reachable; building locally")
        return None
    built = manifest.get("commit")
    if not isinstance(built, str) or not _covers(project_root, built):
        _log("No CI desktop build covers this checkout; building locally")
        return None
    asset = manifest.get("asset")
    expected_sha = manifest.get("sha256")
    size = manifest.get("size")
    if (not isinstance(asset, str) or not _ASSET_RE.fullmatch(asset)
            or not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha)
            or not isinstance(size, int) or isinstance(size, bool) or size <= 0):
        return None

    _log(f"Downloading the CI-signed Hermes.app build {built[:12]}…")
    with tempfile.TemporaryDirectory(prefix="hermes-prebuilt-") as tmp:
        archive = Path(tmp) / asset
        try:
            _download(f"{_RELEASE_URL}/{asset}", archive, timeout=600.0, max_bytes=size)
        except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
            _log(f"CI desktop download failed ({exc}); building locally")
            return None
        if archive.stat().st_size != size or _sha256(archive) != expected_sha:
            _log("CI desktop archive failed its size/sha256 check; building locally")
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
        if not _requirement_ok(app) or _stamp_commit(app) != built:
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
    _log(f"Installed the CI-built, Developer-ID-signed Hermes.app ({built[:12]})")
    return packaged
