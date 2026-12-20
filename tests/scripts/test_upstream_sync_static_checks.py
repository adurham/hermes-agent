"""static_checks.py: undefined names a merge creates that neither the base nor the release tag already has."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SYNC_DIR = REPO_ROOT / "scripts" / "fork" / "upstream_sync"
sys.path.insert(0, str(SYNC_DIR))

import static_checks as sc


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "-c", "user.name=T", "-c", "user.email=t@example.invalid",
         *args], capture_output=True, text=True, check=True).stdout.strip()


def _commit(repo: Path, files: dict[str, str], message: str) -> str:
    for rel, text in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def ruff() -> list[str]:
    return sc.find_ruff(REPO_ROOT)


def _repo(tmp_path: Path, base_files: dict[str, str]) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "--initial-branch", "main")
    return repo, _commit(repo, base_files, "base")


def test_a_name_the_release_stopped_importing_is_caught(tmp_path: Path, ruff: list[str]) -> None:
    repo, base = _repo(tmp_path, {"mod.py": "import helper as kbd\n\nDEFAULT = kbd.LIMIT\n"})
    _git(repo, "checkout", "-q", "-b", "release")
    tag = _commit(repo, {"mod.py": "DEFAULT = 3\n"}, "release dropped the import and the use")
    _git(repo, "checkout", "-q", "main")
    head = _commit(repo, {"mod.py": "DEFAULT = kbd.LIMIT  # fork line survived, the import did not\n"}, "merge")
    found = sc.new_findings(repo, base, head, tag, ruff)
    assert found == [("mod.py", "Undefined name `kbd`", 1)]


def test_names_the_release_itself_leaves_undefined_are_not_the_merges_fault(tmp_path: Path, ruff: list[str]) -> None:
    repo, base = _repo(tmp_path, {"mod.py": "X = 1\n"})
    _git(repo, "checkout", "-q", "-b", "release")
    tag = _commit(repo, {"mod.py": "X = injected_at_runtime\n"}, "release uses a runtime-injected global")
    _git(repo, "checkout", "-q", "main")
    head = _commit(repo, {"mod.py": "X = injected_at_runtime\nY = 2\n"}, "merge")
    assert sc.new_findings(repo, base, head, tag, ruff) == []


def test_findings_already_on_the_base_do_not_count(tmp_path: Path, ruff: list[str]) -> None:
    repo, base = _repo(tmp_path, {"old.py": "Z = never_defined\n"})
    _git(repo, "checkout", "-q", "-b", "release")
    tag = _commit(repo, {"new.py": "W = 1\n"}, "release")
    _git(repo, "checkout", "-q", "main")
    head = _commit(repo, {"new.py": "W = 1\n"}, "merge")
    assert sc.new_findings(repo, base, head, tag, ruff) == []


def test_a_second_use_of_a_known_undefined_name_is_still_new(tmp_path: Path, ruff: list[str]) -> None:
    repo, base = _repo(tmp_path, {"mod.py": "A = ghost\n"})
    head = _commit(repo, {"mod.py": "A = ghost\nB = ghost\n"}, "merge")
    assert sc.new_findings(repo, base, head, "", ruff) == [("mod.py", "Undefined name `ghost`", 1)]


def test_exit_codes_and_a_run_that_cannot_happen_never_reads_as_a_pass(tmp_path: Path,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    repo, base = _repo(tmp_path, {"mod.py": "A = 1\n"})
    assert sc.main(["--repo", str(repo), "--base", base, "--head", "no-such-rev"]) == 2
    assert "COULD NOT RUN" in capsys.readouterr().out
