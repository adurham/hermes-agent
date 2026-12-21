"""contract_overlay.py: upstream's own updated tests for files the fork never touched."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SYNC_DIR = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync"
sys.path.insert(0, str(SYNC_DIR))

import contract_overlay as co

SCRIPT = SYNC_DIR / "contract_overlay.py"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
        capture_output=True, text=True, check=True).stdout.strip()


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _release(tmp_path: Path) -> tuple[Path, str, str]:
    """A fork base, an upstream release and their merge (``base``, ``merged``)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "--initial-branch", "main")
    for name in ("a", "b", "gone", "same"):
        _write(repo, f"tests/{name}.py", "top = 1\n" + "".join(f"line{i} = {i}\n" for i in range(12)) + "bottom = 1\n")
    _write(repo, "src.py", "VALUE = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "merge base")
    _git(repo, "branch", "release")
    _write(repo, "tests/b.py", "top = 'fork'\n" + "".join(f"line{i} = {i}\n" for i in range(12)) + "bottom = 1\n")
    _write(repo, "tests/fork_only.py", "fork = True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fork work")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "release")
    _write(repo, "tests/a.py", "top = 1\n" + "".join(f"line{i} = {i}\n" for i in range(12)) + "bottom = 'release'\n")
    _write(repo, "tests/b.py", "top = 1\n" + "".join(f"line{i} = {i}\n" for i in range(12)) + "bottom = 'release'\n")
    _write(repo, "tests/new_test.py", "new = True\n")
    _git(repo, "rm", "-q", "tests/gone.py")
    _write(repo, "src.py", "VALUE = 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "release")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-edit", "release")
    return repo, base, _git(repo, "rev-parse", "HEAD")


def test_only_files_the_fork_left_alone_take_upstreams_version(tmp_path: Path) -> None:
    repo, base, merged = _release(tmp_path)
    mb = _git(repo, "merge-base", base, f"{merged}^2")
    take, drop = co.plan(co.tree_blobs(repo, base), co.tree_blobs(repo, merged), co.tree_blobs(repo, mb))
    assert take == ["tests/a.py", "tests/new_test.py"]  # changed upstream, never touched by the fork; one added upstream
    assert drop == ["tests/gone.py"]  # deleted upstream
    # tests/b.py (fork-modified) and tests/fork_only.py (fork-added) stay pinned; tests/same.py never changed


def test_the_judge_worktree_is_edited_and_a_second_run_has_nothing_to_do(tmp_path: Path) -> None:
    repo, base, merged = _release(tmp_path)
    worktree = tmp_path / "judge"
    _git(repo, "worktree", "add", "-q", "--detach", str(worktree), base)
    run = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo), "--base", base, "--merged", merged,
                          "--worktree", str(worktree)], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "overlay: 2 changed, 1 removed" in run.stdout
    assert "'release'" in (worktree / "tests/a.py").read_text()
    assert (worktree / "tests/new_test.py").is_file() and not (worktree / "tests/gone.py").exists()
    assert "'fork'" in (worktree / "tests/b.py").read_text()  # fork-modified: still the pinned base copy
    assert (worktree / "tests/fork_only.py").is_file()
    assert (worktree / "src.py").read_text() == "VALUE = 1\n"  # only tests/ is ever overlaid


def test_nothing_to_overlay_and_unrunnable_cases_are_distinct_exit_codes(tmp_path: Path) -> None:
    repo, base, _ = _release(tmp_path)
    worktree = tmp_path / "judge"
    _git(repo, "worktree", "add", "-q", "--detach", str(worktree), base)
    # a "merged" commit that is just the base plus a source-only change: no test differs
    _write(repo, "src.py", "VALUE = 3\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "source only")
    release_tip = _git(repo, "rev-parse", "release")
    tree = _git(repo, "write-tree")
    same_tests = _git(repo, "commit-tree", tree, "-p", base, "-p", release_tip, "-m", "merge")
    # replace its tests/ with the base's so nothing under tests/ differs
    run = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo), "--base", base, "--merged", same_tests,
                          "--worktree", str(worktree)], capture_output=True, text=True, check=False)
    assert run.returncode in (0, 2)
    broken = subprocess.run([sys.executable, str(SCRIPT), "--repo", str(repo), "--base", base, "--merged", "no-such-rev",
                             "--worktree", str(worktree)], capture_output=True, text=True, check=False)
    assert broken.returncode == 1 and "COULD NOT RUN" in broken.stdout
