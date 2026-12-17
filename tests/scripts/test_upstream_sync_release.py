"""Tests for scripts/fork/upstream_sync/sync_upstream_release.py (report mode)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync" / "sync_upstream_release.py"


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True)


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "--initial-branch", "main")
    _git(path, "config", "user.name", "Test")
    _git(path, "config", "user.email", "test@example.invalid")
    _git(path, "config", "commit.gpgsign", "false")


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for rel, text in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _sandbox(tmp_path: Path, upstream_change: dict[str, str] | None = None,
             fork_change: dict[str, str] | None = None, tag: str = "v9.9.0"):
    """upstream repo at base + tagged commit; fork origin (bare) at base + fork commit."""
    upstream = tmp_path / "upstream"
    _init_repo(upstream)
    base = _commit(upstream, {"README.md": "line one\nline two\n", "docs/keep.txt": "keep\n"}, "base")
    if upstream_change is not None:
        _commit(upstream, upstream_change, "upstream change")
    _git(upstream, "tag", tag, "HEAD" if upstream_change is not None else base)

    fork_work = tmp_path / "fork-work"
    _init_repo(fork_work)
    _git(fork_work, "remote", "add", "upstream", str(upstream))
    _git(fork_work, "fetch", "-q", "upstream", "main")
    _git(fork_work, "checkout", "-q", "-B", "main", base)
    _commit(fork_work, fork_change or {"fork.txt": "fork\n"}, "fork change")

    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "--initial-branch", "main", str(origin)], check=True)
    _git(fork_work, "remote", "add", "origin", str(origin))
    _git(fork_work, "push", "-q", "origin", "main")
    return upstream, fork_work, origin


def _run(tmp_path: Path, fork_work: Path, origin: Path, upstream: Path, tag: str, *extra: str):
    args = [
        sys.executable, str(SCRIPT),
        "--repo", str(tmp_path / "staging"),
        "--live-repo", str(fork_work),
        "--state-dir", str(tmp_path / "state"),
        "--origin-url", str(origin),
        "--upstream-url", str(upstream),
        "--tag", tag,
        *extra,
    ]
    return subprocess.run(args, capture_output=True, text=True, check=False, timeout=120)


def _state(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "state" / "state.json").read_text())


def test_clean_merge_is_reported_once(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change={"docs/keep.txt": "keep\nmore\n"})
    first = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert first.returncode == 0, first.stderr
    assert "v9.9.0 is a clean merge into main" in first.stdout
    assert _state(tmp_path)["tags"]["v9.9.0"]["tier"] == 0
    assert _state(tmp_path)["tags"]["v9.9.0"]["status"] == "clean"

    second = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert second.returncode == 0
    assert second.stdout == ""


def test_conflict_writes_handoff_and_is_announced_once(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(
        tmp_path,
        upstream_change={"README.md": "line one\nupstream line two\n"},
        fork_change={"README.md": "line one\nfork line two\n"},
    )
    first = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert first.returncode == 0, first.stderr
    assert "needs a hand merge" in first.stdout and "README.md" in first.stdout
    handoff = tmp_path / "state" / "handoff" / "v9.9.0.md"
    assert handoff.is_file() and "README.md" in handoff.read_text()
    tag_state = _state(tmp_path)["tags"]["v9.9.0"]
    assert tag_state["tier"] == 2 and tag_state["status"] == "handoff"
    assert tag_state["conflicts"] == ["README.md"]
    staging = tmp_path / "staging"
    assert _git(staging, "status", "--porcelain").stdout == ""
    assert _git(staging, "rev-parse", "HEAD").stdout.strip() == _git(origin, "rev-parse", "main").stdout.strip()

    second = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert second.returncode == 0
    assert second.stdout == ""


def test_tag_already_merged_is_silent(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change=None)
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert _state(tmp_path)["tags"]["v9.9.0"]["status"] == "merged"


def test_land_mode_without_signing_key_is_refused_once(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change={"docs/keep.txt": "keep\nmore\n"})
    missing = str(tmp_path / "no-such-key")
    first = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land", "--signing-key", missing, *_arm_args(tmp_path))
    assert first.returncode == 0, first.stderr
    assert "signing-key" in first.stdout
    assert _state(tmp_path)["tags"]["v9.9.0"].get("last_error") == "signing-key"
    assert _git(tmp_path / "staging", "rev-parse", "HEAD").stdout.strip() == _git(origin, "rev-parse", "main").stdout.strip()

    second = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land", "--signing-key", missing, *_arm_args(tmp_path))
    assert second.returncode == 0
    assert second.stdout == ""


def test_fork_log_resolver_unions_entries_newest_first() -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("sync_upstream_release", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    conflict = (
        "## Log (newest first)\n\n"
        "<<<<<<< HEAD\n### 2026-12-10 — ours\n- ours\n\n=======\n### 2026-12-11 — theirs\n- theirs\n\n>>>>>>> v9.9.0\n### 2026-01-01 — old\n- old\n"
    )
    out = module.resolve_fork_log(conflict)
    assert "<<<<<<<" not in out and ">>>>>>>" not in out
    assert out.index("2026-12-11 — theirs") < out.index("2026-12-10 — ours") < out.index("2026-01-01 — old")
    assert "## Log (newest first)" in out


def _arm_args(tmp_path: Path) -> list[str]:
    import hashlib

    manifest = tmp_path / "MANIFEST.sha256"
    armed = tmp_path / "ARMED"
    manifest.write_text("test-manifest\n")
    armed.write_text(hashlib.sha256(manifest.read_bytes()).hexdigest() + "\n")
    return ["--manifest", str(manifest), "--armed-file", str(armed)]


def _signing_key(tmp_path: Path) -> str:
    key = tmp_path / "id_ed25519_test"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    return str(key)


def test_sensitive_path_forces_handoff(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(
        tmp_path, upstream_change={"scripts/fork/upstream_sync/gate.sh": "tampered\n"})
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert result.returncode == 0, result.stderr
    assert "sensitive path" in result.stdout
    tag_state = _state(tmp_path)["tags"]["v9.9.0"]
    assert tag_state["tier"] == 2 and tag_state["status"] == "handoff"
    assert "scripts/fork/upstream_sync/gate.sh" in tag_state["sensitive"]
    assert "Sensitive paths" in (tmp_path / "state" / "handoff" / "v9.9.0.md").read_text()


def test_fork_only_paths_do_not_count_as_sensitive(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(
        tmp_path,
        upstream_change={"docs/keep.txt": "keep\nmore\n"},
        fork_change={"scripts/fork/own.txt": "fork tooling\n"},
    )
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert result.returncode == 0, result.stderr
    assert "clean merge" in result.stdout
    tag_state = _state(tmp_path)["tags"]["v9.9.0"]
    assert tag_state["tier"] == 0 and tag_state["sensitive"] == []


def test_land_mode_to_rehearsal_ref_signs_and_skips_hooks(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change={"docs/keep.txt": "keep\nmore\n"})
    # First run bootstraps the staging clone; install a failing hook to prove land mode does not rely on hooks.
    first = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert first.returncode == 0, first.stderr
    hook = tmp_path / "staging" / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    key = _signing_key(tmp_path)
    ref = "refs/heads/upstream-sync/rehearsal"
    landed = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land",
                  "--signing-key", key, "--gate-cmd", "true", "--target-ref", ref)
    assert landed.returncode == 0, landed.stderr
    assert "merged v9.9.0" in landed.stdout
    remote_sha = _git(origin, "rev-parse", ref).stdout.strip()
    raw = _git(tmp_path / "staging", "cat-file", "commit", remote_sha).stdout
    assert "gpgsig " in raw
    assert "Hermes Upstream Sync <amdnative@gmail.com>" in raw
    assert _state(tmp_path)["tags"]["v9.9.0"]["status"] == "landed"


def test_land_gate_failure_resets_and_keeps_origin(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change={"docs/keep.txt": "keep\nmore\n"})
    before = _git(origin, "rev-parse", "main").stdout.strip()
    key = _signing_key(tmp_path)
    failed = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land",
                  "--signing-key", key, "--gate-cmd", "false", *_arm_args(tmp_path))
    assert failed.returncode == 0, failed.stderr
    assert "gate-failed" in failed.stdout
    assert _git(origin, "rev-parse", "main").stdout.strip() == before
    staging = tmp_path / "staging"
    assert _git(staging, "status", "--porcelain").stdout == ""
    assert _git(staging, "rev-parse", "HEAD").stdout.strip() == before


def test_land_retries_when_origin_moves_during_gate(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change={"docs/keep.txt": "keep\nmore\n"})
    marker = tmp_path / "meddled"
    meddle = tmp_path / "gate-meddle.sh"
    meddle.write_text(f"""#!/usr/bin/env bash
set -e
if [ ! -f "{marker}" ]; then
  touch "{marker}"
  rm -rf "{tmp_path}/meddler"
  git clone -q "{origin}" "{tmp_path}/meddler"
  git -C "{tmp_path}/meddler" config user.name Meddler
  git -C "{tmp_path}/meddler" config user.email meddler@example.invalid
  git -C "{tmp_path}/meddler" config commit.gpgsign false
  echo meddle > "{tmp_path}/meddler/meddle.txt"
  git -C "{tmp_path}/meddler" add meddle.txt
  git -C "{tmp_path}/meddler" commit -q -m meddle
  git -C "{tmp_path}/meddler" push -q origin main
fi
exit 0
""")
    meddle.chmod(0o755)
    key = _signing_key(tmp_path)
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land",
                  "--signing-key", key, "--gate-cmd", str(meddle), *_arm_args(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "merged v9.9.0" in result.stdout
    main_sha = _git(origin, "rev-parse", "main").stdout.strip()
    parents = _git(origin, "rev-list", "--parents", "-n", "1", main_sha).stdout.split()
    assert len(parents) == 3  # merge commit
    assert "meddle.txt" in _git(origin, "ls-tree", "--name-only", main_sha).stdout
    log = (tmp_path / "state" / "sync.log").read_text()
    assert "push rejected on attempt 1" in log and "attempt 2" in log


def test_unresolved_state_realerts_after_24h(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change={"docs/keep.txt": "keep\nmore\n"})
    first = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert "clean merge" in first.stdout
    state_path = tmp_path / "state" / "state.json"
    state = json.loads(state_path.read_text())
    state["notified"]["tag:v9.9.0"]["ts"] = 0
    state_path.write_text(json.dumps(state))
    again = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert "clean merge" in again.stdout


def test_watchdog_alerts_when_last_success_is_stale(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change=None)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(json.dumps({"last_success": "2026-01-01T00:00:00Z", "tags": {}, "notified": {}}))
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert result.returncode == 0, result.stderr
    assert "no successful run since" in result.stdout


def test_github_changes_are_preserved_not_taken(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(
        tmp_path,
        upstream_change={".github/workflows/ci.yml": "name: ci\non: push\n", "docs/keep.txt": "keep\nmore\n"},
    )
    key = _signing_key(tmp_path)
    ref = "refs/heads/upstream-sync/rehearsal"
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land",
                  "--signing-key", key, "--gate-cmd", "true", "--target-ref", ref)
    assert result.returncode == 0, result.stderr
    assert "merged v9.9.0" in result.stdout and "preserved .github" in result.stdout
    tree = _git(origin, "ls-tree", "-r", "--name-only", ref).stdout.split()
    assert ".github/workflows/ci.yml" not in tree
    assert "docs/keep.txt" in tree
    state = _state(tmp_path)["tags"]["v9.9.0"]
    assert state["deferred_github"] == [".github/workflows/ci.yml"]


def test_unarmed_land_runs_report_mode(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change={"docs/keep.txt": "keep\nmore\n"})
    missing_armed = tmp_path / "NO_ARMED"
    unarmed = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land",
                   "--armed-file", str(missing_armed))
    assert unarmed.returncode == 0, unarmed.stderr
    assert "disarmed" in unarmed.stdout and "clean merge" in unarmed.stdout
    before = _git(origin, "rev-parse", "main").stdout.strip()

    armed = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land",
                 "--signing-key", _signing_key(tmp_path), "--gate-cmd", "true", *_arm_args(tmp_path))
    assert armed.returncode == 0, armed.stderr
    assert "merged v9.9.0" in armed.stdout
    assert _git(origin, "rev-parse", "main").stdout.strip() != before


def _resolution_setup(tmp_path: Path, origin: Path, upstream: Path, tag: str,
                      files: dict[str, str]) -> str:
    import hashlib

    base = _git(origin, "rev-parse", "main").stdout.strip()
    tag_sha = _git(upstream, "rev-parse", f"refs/tags/{tag}^{{commit}}").stdout.strip()
    rid = f"{tag}__{tag_sha[:12]}__{base[:12]}"
    rdir = tmp_path / "state" / "resolutions" / rid
    entries = {}
    for rel, text in files.items():
        target = rdir / "files" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = text.encode("utf-8")
        target.write_bytes(data)
        entries[rel] = {"action": "write", "sha256": hashlib.sha256(data).hexdigest()}
    (rdir / "resolution.json").write_text(json.dumps({
        "tag": tag, "sha": tag_sha, "base": base, "files": entries,
    }))
    return rid


def test_valid_resolution_lands_a_tier2_conflict(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(
        tmp_path,
        upstream_change={"README.md": "line one\nupstream line two\n"},
        fork_change={"README.md": "line one\nfork line two\n"},
    )
    _resolution_setup(tmp_path, origin, upstream, "v9.9.0", {"README.md": "line one\nfork line two\nupstream line two\n"})
    key = _signing_key(tmp_path)
    ref = "refs/heads/upstream-sync/rehearsal"
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land",
                  "--signing-key", key, "--gate-cmd", "true", "--target-ref", ref)
    assert result.returncode == 0, result.stderr
    assert "merged v9.9.0" in result.stdout
    body = _git(origin, "show", f"{ref}:README.md").stdout
    assert body == "line one\nfork line two\nupstream line two\n"
    state = _state(tmp_path)["tags"]["v9.9.0"]
    assert state["status"] == "landed" and state["resolution_used"] is True


def test_resolution_touching_extra_path_is_rejected(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(
        tmp_path,
        upstream_change={"README.md": "line one\nupstream line two\n"},
        fork_change={"README.md": "line one\nfork line two\n"},
    )
    _resolution_setup(tmp_path, origin, upstream, "v9.9.0", {
        "README.md": "line one\nupstream line two\nfork line two\n",
        "docs/keep.txt": "hijacked\n",
    })
    before = _git(origin, "rev-parse", "main").stdout.strip()
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert result.returncode == 0, result.stderr
    assert "needs a hand merge" in result.stdout
    assert _git(origin, "rev-parse", "main").stdout.strip() == before


def test_resolution_with_conflict_markers_is_rejected(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(
        tmp_path,
        upstream_change={"README.md": "line one\nupstream line two\n"},
        fork_change={"README.md": "line one\nfork line two\n"},
    )
    _resolution_setup(tmp_path, origin, upstream, "v9.9.0", {
        "README.md": "<<<<<<< HEAD\nfork\n=======\nupstream\n>>>>>>> v9.9.0\n",
    })
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0")
    assert result.returncode == 0, result.stderr
    assert "needs a hand merge" in result.stdout


def test_land_writes_deploy_request_for_main(tmp_path: Path) -> None:
    upstream, fork_work, origin = _sandbox(tmp_path, upstream_change={"docs/new.txt": "release\n"})
    key = _signing_key(tmp_path)
    result = _run(tmp_path, fork_work, origin, upstream, "v9.9.0", "--mode", "land",
                  "--signing-key", key, "--gate-cmd", "true", *_arm_args(tmp_path))
    assert result.returncode == 0, result.stderr
    assert "merged v9.9.0" in result.stdout
    req = json.loads((tmp_path / "state" / "deploy_request.json").read_text())
    head = _git(origin, "rev-parse", "main").stdout.strip()
    assert req["tag"] == "v9.9.0" and req["sha"] == head
