"""The sync gate's Foreman scan keeps the findings in files that differ from the upstream tag."""

from __future__ import annotations

import subprocess
import sys
import types
from dataclasses import dataclass
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync"))

import foreman_scan


@dataclass
class Finding:  # the fields foreman.detector.Finding exposes
    rule: str
    file: str
    line: int
    message: str
    allowed: bool = False


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, timeout=60)


@pytest.mark.parametrize(("path", "expected"), [("forked.py", 1), ("upstream.py", 0)])
def test_only_findings_in_fork_changed_files_block(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str, expected: int) -> None:
    _git(tmp_path, "init", "-q")
    for name in ("forked.py", "upstream.py"):
        (tmp_path / name).write_text("one\n", encoding="utf-8")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "release")
    _git(tmp_path, "tag", "v1.0.0")
    (tmp_path / "forked.py").write_text("two\n", encoding="utf-8")
    _git(tmp_path, "commit", "-q", "-am", "fork change")

    detector = types.ModuleType("foreman.detector")
    detector.Repo = lambda *_a, **_k: None
    detector.scan_range = lambda *_a: types.SimpleNamespace(
        findings=[Finding("test-skipped", path, 3, "skipped")], errors=[])
    monkeypatch.setitem(sys.modules, "foreman", types.ModuleType("foreman"))
    monkeypatch.setitem(sys.modules, "foreman.detector", detector)

    code = foreman_scan.main(["--repo", str(tmp_path), "--base", "HEAD~1", "--upstream-tag", "v1.0.0",
                              "--skip-canary"])
    assert code == expected
