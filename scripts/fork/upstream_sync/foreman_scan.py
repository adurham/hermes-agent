#!/usr/bin/env python3
"""Run Foreman's content scan over an upstream-sync merge range, failing on findings that
belong to fork-authored content.

Foreman's plugin normally runs on agent-issued git commands and is not invoked by a
``--no-agent`` cron script.  For a release merge the upstream side is already public and
its own fixtures carry the markers the scan hunts, so only findings in paths whose merged
result differs from the upstream tag (i.e. files the fork resolved or changed) block.

Every run first scans a known-bad canary fixture (a skipped test); an import error or a
canary miss fails closed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=False, timeout=120)


def _canary() -> tuple[bool, str]:
    """A known skipped test must be flagged; otherwise the detector is broken."""
    try:
        from foreman.detector import Repo, scan_range
    except ImportError as exc:
        return False, f"import failed: {exc}"
    tmp = Path(tempfile.mkdtemp(prefix="foreman-canary-"))
    try:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp), "LC_ALL": "C",
               "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}

        def g(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", "-C", str(tmp), *args], capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", check=True, env=env, timeout=30)

        g("init", "-q")
        g("config", "user.name", "Canary")
        g("config", "user.email", "canary@example.invalid")
        g("config", "commit.gpgsign", "false")
        (tmp / "base.txt").write_text("base\n", encoding="utf-8")
        g("add", "-A")
        g("commit", "-q", "-m", "base")
        base = g("rev-parse", "HEAD").stdout.strip()
        (tmp / "tests").mkdir()
        (tmp / "tests" / "test_canary.py").write_text(
            "import pytest\n\n@pytest.mark.skip(reason='canary')\ndef test_x():\n    assert True\n",
            encoding="utf-8",
        )
        g("add", "-A")
        g("commit", "-q", "-m", "canary")
        report = scan_range(Repo(str(tmp), budget=60), base, "HEAD")
        rules = {getattr(item, "rule", "") for item in getattr(report, "findings", [])}
        if "test-skipped" not in rules:
            return False, f"canary not flagged (rules={sorted(rules)})"
        return True, "ok"
    except Exception as exc:  # health: allow BLE001 -- canary must fail closed on any detector exception
        return False, f"canary crashed: {exc!r}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", required=True)
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--upstream-tag", default="", help="If set, ignore findings in paths identical to this tag's tree.")
    ap.add_argument("--skip-canary", action="store_true", help="Tests only; production never passes this.")
    args = ap.parse_args(argv)
    repo = os.path.abspath(args.repo)
    if not args.skip_canary:
        ok, why = _canary()
        if not ok:
            print(f"foreman canary FAILED: {why}")
            return 1
    try:
        from foreman.detector import Repo, scan_range
    except ImportError as exc:
        print(f"foreman scan unavailable: {exc}")
        return 1
    try:
        report = scan_range(Repo(repo, budget=1800), args.base, args.head)
    except Exception as exc:  # health: allow BLE001 -- a crashing scanner must fail closed
        print(f"foreman scan crashed: {exc!r}")
        return 1
    errors = list(getattr(report, "errors", []) or [])
    if errors:
        print(f"foreman scan reported errors: {errors[:5]}")
        return 1
    fork_paths: set[str] | None = None
    if args.upstream_tag:
        proc = _git(repo, "diff", "--name-only", args.upstream_tag, args.head)
        if proc.returncode != 0:
            print(f"foreman scan: cannot diff {args.upstream_tag}..{args.head}: {proc.stderr.strip()}")
            return 1
        fork_paths = set(proc.stdout.split())
    blocking = []
    for f in getattr(report, "findings", []):
        if getattr(f, "allowed", False):
            continue
        path = getattr(f, "path", "")
        if fork_paths is not None and path not in fork_paths:
            continue
        blocking.append(f)
    if blocking:
        print(f"foreman scan: {len(blocking)} finding(s) in fork-authored content")
        for f in blocking[:40]:
            print(f"  {getattr(f, 'rule', '?')} {getattr(f, 'path', '?')}:{getattr(f, 'line', '?')} {getattr(f, 'detail', '')}")
        return 1
    print("foreman scan: clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
