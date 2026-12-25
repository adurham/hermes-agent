"""candidate_guards.sh: the gate stage that checks a release's own guard scripts instead of holding it."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync" / "candidate_guards.sh"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "-c", "user.name=T", "-c", "user.email=t@example.invalid",
         *args], capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "check").write_text("#!/usr/bin/env python3\n")
    (repo / "scripts" / "check_no_tmp_literals.py").write_text("print('guard v1')\n")
    (repo / "scripts" / "pre_push.py").write_text("print('pre-push v1')\n")
    (repo / "lefthook.yml").write_text("pre-push:\n  commands:\n    guards:\n      run: scripts/pre_push.py\n")
    (repo / "app.py").write_text("x = 1\n")
    _git(repo, "init", "-q", "--initial-branch", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo, _git(repo, "rev-parse", "HEAD")


def _run(repo: Path, base: str, *, guard_cmd: str = "true") -> subprocess.CompletedProcess[str]:
    merged = _git(repo, "rev-parse", "HEAD")
    env = {**os.environ, "UPSTREAM_SYNC_GUARD_CMD": guard_cmd}
    return subprocess.run(["bash", str(SCRIPT), str(repo), base, merged], capture_output=True, text=True,
                          env=env, check=False)


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def test_a_release_that_leaves_the_guards_alone_skips_the_stage(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    (repo / "app.py").write_text("x = 2\n")
    _commit(repo, "release")
    result = _run(repo, base, guard_cmd="false")  # would fail if it ran
    assert result.returncode == 0 and "skipped" in result.stdout


def test_a_changed_guard_that_still_passes_on_the_merged_tree_is_accepted(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    (repo / "scripts" / "check_no_tmp_literals.py").write_text("print('guard v2')\n")
    _commit(repo, "release")
    result = _run(repo, base)
    assert result.returncode == 0, result.stdout
    assert "check_no_tmp_literals.py" in result.stdout and "candidate-guards: OK" in result.stdout


def test_a_guard_that_rejects_the_merged_tree_fails_the_stage(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    (repo / "scripts" / "pre_push.py").write_text("print('pre-push v2')\n")
    _commit(repo, "release")
    result = _run(repo, base, guard_cmd="echo guard says no; exit 3")
    assert result.returncode == 1
    assert "guard says no" in result.stdout and "reject the merged tree" in result.stdout


def test_a_deleted_or_renamed_guard_fails_the_stage(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    (repo / "scripts" / "check_no_tmp_literals.py").rename(repo / "scripts" / "check_tmp.py")
    _commit(repo, "release")
    result = _run(repo, base)
    assert result.returncode == 1
    assert "scripts/check_no_tmp_literals.py" in result.stdout and "missing after the merge" in result.stdout


def test_unwiring_the_pre_push_hook_fails_the_stage(tmp_path: Path) -> None:
    repo, base = _repo(tmp_path)
    (repo / "lefthook.yml").write_text("pre-commit:\n  commands: {}\n")
    _commit(repo, "release")
    result = _run(repo, base)
    assert result.returncode == 1 and "no longer wires scripts/pre_push.py" in result.stdout


def test_the_patient_runner_gives_the_hook_longer_step_limits(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import patient_pre_push

    limits: list[float] = []
    monkeypatch.setattr(subprocess, "run", lambda *_a, **kw: limits.append(kw.get("timeout")))
    monkeypatch.setattr(sys, "argv", list(sys.argv))
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "pre_push.py").write_text(
        "import subprocess\nsubprocess.run(['step'], timeout=300)\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    patient_pre_push.main([])
    assert limits == [300 * patient_pre_push.SCALE]


def test_upstream_edits_to_guard_scripts_no_longer_hold_a_release() -> None:
    import sys
    sys.path.insert(0, str(SCRIPT.parent))
    import sync_upstream_release as drv

    held = ("scripts/check", "scripts/check_bash_shebangs.py", "scripts/pre_push.py", "lefthook.yml")
    for path in held:
        assert not any(path == p or path.startswith(p) for p in drv.SENSITIVE_PREFIXES), path
    for path in ("scripts/fork/upstream_sync/gate.sh", "hermes_cli/update_contract_gate.py"):
        assert any(path == p or path.startswith(p) for p in drv.SENSITIVE_PREFIXES), path
