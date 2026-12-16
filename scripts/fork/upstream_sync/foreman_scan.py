#!/usr/bin/env python3
"""Run Foreman's content scan over an upstream-sync merge range, failing on findings that
belong to fork-authored content.

Foreman's plugin normally runs on agent-issued git commands and is not invoked by a
``--no-agent`` cron script.  For a release merge the upstream side is already public and
its own fixtures carry the markers the scan hunts, so only findings in paths whose merged
result differs from the upstream tag (i.e. files the fork resolved or changed) block.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def _git(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=False, timeout=120)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base", required=True)
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--upstream-tag", default="", help="If set, ignore findings in paths identical to this tag's tree.")
    args = ap.parse_args(argv)
    repo = os.path.abspath(args.repo)
    try:
        from foreman.detector import Repo, scan_range
    except ImportError as exc:
        print(f"foreman scan unavailable: {exc}")
        return 1
    report = scan_range(Repo(repo, budget=1800), args.base, args.head)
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
