#!/usr/bin/env python3
"""Second chance for the pinned contract gate: upstream's own updated tests (pinned, stdlib only).

gate.sh judges a merge with the BASE copies of ``tests/`` so a merge cannot weaken the tests that
judge it. But a release that changes an API changes its own tests in the same release, and the old
base tests then fail against the new source (a removed constant, a new required argument, a
reshaped result). The pinned run alone would stall the sync on every such release.

This helper rebuilds the judge for a retry: for every file under ``tests/`` that the fork has NOT
modified since the merge base (its base blob equals its merge-base blob) and that the merged tree
carries differently, the judge takes the merged copy (upstream's), including files upstream added
and removing files upstream deleted. Tests the fork modified or added stay pinned to the base.

    contract_overlay.py --repo REPO --base BASE --merged MERGED --worktree WT

``WT`` is a git worktree at the pinned judge commit; it is edited in place (the caller commits).
Prints ``overlay: N changed, M removed`` then the paths. Exit 0: overlay applied; 2: nothing to
overlay (the pinned failure stands); 1: could not run.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

MAX_LISTED = 40
ROOT = "tests"


def git(repo: Path, *args: str, stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args], input=stdin,
                          capture_output=True, check=False, timeout=600)


def tree_blobs(repo: Path, rev: str) -> dict[str, str]:
    """``{path: blob sha}`` for every file under tests/ at ``rev``."""
    proc = git(repo, "ls-tree", "-r", "-z", rev, "--", ROOT)
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-tree {rev} failed: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
    out: dict[str, str] = {}
    for entry in proc.stdout.split(b"\0"):
        if not entry:
            continue
        meta, _, path = entry.partition(b"\t")
        out[path.decode("utf-8", "surrogateescape")] = meta.split()[2].decode()
    return out


def plan(base: dict[str, str], merged: dict[str, str], merge_base: dict[str, str]) -> tuple[list[str], list[str]]:
    """(paths to take from the merged tree, paths to delete) among files the fork left alone."""
    take: list[str] = []
    drop: list[str] = []
    for path in sorted(set(base) | set(merged) | set(merge_base)):
        now, new, origin = base.get(path, ""), merged.get(path, ""), merge_base.get(path, "")
        if now == new or now != origin:
            continue  # unchanged by the release, or modified by the fork since the merge base: stays pinned
        (take if new else drop).append(path)
    return take, drop


def apply(worktree: Path, merged: str, take: list[str], drop: list[str]) -> None:
    if take:
        proc = git(worktree, "checkout", merged, "--pathspec-from-file=-", "--pathspec-file-nul",
                   stdin=b"\0".join(p.encode("utf-8", "surrogateescape") for p in take) + b"\0")
        if proc.returncode != 0:
            raise RuntimeError(f"checkout of upstream tests failed: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
    if drop:
        proc = git(worktree, "rm", "-q", "-f", "--ignore-unmatch", "--pathspec-from-file=-", "--pathspec-file-nul",
                   stdin=b"\0".join(p.encode("utf-8", "surrogateescape") for p in drop) + b"\0")
        if proc.returncode != 0:
            raise RuntimeError(f"removal of upstream-deleted tests failed: {proc.stderr.decode('utf-8', 'replace')[-300:]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--merged", required=True)
    parser.add_argument("--worktree", required=True)
    args = parser.parse_args(argv)
    repo, worktree = Path(args.repo), Path(args.worktree)
    try:
        merge_base_sha = git(repo, "merge-base", args.base, f"{args.merged}^2").stdout.decode().strip()
        if not merge_base_sha:
            raise RuntimeError("no merge base between the base and the release")
        take, drop = plan(tree_blobs(repo, args.base), tree_blobs(repo, args.merged), tree_blobs(repo, merge_base_sha))
        if not take and not drop:
            print("overlay: nothing to overlay")
            return 2
        apply(worktree, args.merged, take, drop)
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"overlay: COULD NOT RUN: {exc}")
        return 1
    print(f"overlay: {len(take)} changed, {len(drop)} removed")
    for path in (take + drop)[:MAX_LISTED]:
        print(f"  {path}")
    if len(take) + len(drop) > MAX_LISTED:
        print(f"  ... and {len(take) + len(drop) - MAX_LISTED} more")
    return 0


if __name__ == "__main__":
    sys.exit(main())
