#!/usr/bin/env python3
"""Seconds-long static gate for an upstream release merge (pinned, stdlib only).

Git merges by hunk, so a fork-only line can reference a name the release stopped importing and still
merge cleanly: the merged module then dies at import (``NameError``) while the contract suite stays
green. This finds that class directly: undefined names (ruff F821) that the merged tree has and
neither the base tree nor the upstream tag has. Upstream's own tree carries thousands of F821 hits
from names injected at runtime, so the baseline is what base and tag already show for the same
file and name, never zero; only what the merge itself creates counts.

    static_checks.py --repo DIR --base REV [--head REV] [--tag TAG]

Exit 0: nothing new. Exit 1: new undefined names (listed). Exit 2: the check could not run (the gate
treats that as a failure; it never reads as a pass).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from pathlib import Path

RULE = "F821"
MAX_LISTED = 40


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
                          capture_output=True, check=False, timeout=600)


def export_python(repo: Path, rev: str, dest: Path) -> None:
    """Every tracked .py at ``rev`` into ``dest`` (no checkout, no hooks)."""
    proc = git(repo, "archive", "--format=tar", rev, "--", ":(glob)**/*.py")
    if proc.returncode != 0:
        raise RuntimeError(f"git archive {rev} failed: {proc.stderr.decode('utf-8', 'replace')[-300:]}")
    tmp = dest / ".archive.tar"
    tmp.write_bytes(proc.stdout)
    with tarfile.open(tmp) as tar:
        tar.extractall(dest, filter="data")
    tmp.unlink()


def ruff_findings(ruff: list[str], root: Path) -> Counter[tuple[str, str]]:
    proc = subprocess.run(
        [*ruff, "check", "--isolated", "--no-cache", "--select", RULE, "--output-format", "json", "--exit-zero",
         "--exclude", "node_modules", "--exclude", ".venv", "."],
        cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
        stdin=subprocess.DEVNULL, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ruff failed: {proc.stderr.strip()[:300]}")
    found: Counter[tuple[str, str]] = Counter()
    for diag in json.loads(proc.stdout or "[]"):
        rel = Path(diag["filename"]).resolve().relative_to(root.resolve()).as_posix()
        found[(rel, diag.get("message", ""))] += 1
    return found


def find_ruff(repo: Path) -> list[str]:
    sys.path.insert(0, str(repo))
    from scripts.code_health.ruff_runner import resolve_ruff  # the repo's pinned-ruff resolver

    return list(resolve_ruff(repo))


def new_findings(repo: Path, base: str, head: str, tag: str, ruff: list[str]) -> list[tuple[str, str, int]]:
    """(path, message, extra) for findings in ``head`` beyond what ``base`` and ``tag`` already show."""
    with tempfile.TemporaryDirectory(prefix="static-checks-") as tmp:
        trees = {name: Path(tmp) / name for name in ("base", "head", "tag")}
        found: dict[str, Counter[tuple[str, str]]] = {}
        for name, rev in (("base", base), ("head", head), ("tag", tag)):
            if name == "tag" and not tag:
                found[name] = Counter()
                continue
            trees[name].mkdir()
            export_python(repo, rev, trees[name])
            found[name] = ruff_findings(ruff, trees[name])
    out = []
    for key, count in sorted(found["head"].items()):
        extra = count - max(found["base"].get(key, 0), found["tag"].get(key, 0))
        if extra > 0:
            out.append((key[0], key[1], extra))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--tag", default="", help="upstream release tag: its own findings are not the merge's")
    args = parser.parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        ruff = find_ruff(repo)
        tag = f"refs/tags/{args.tag}" if args.tag and not args.tag.startswith("refs/") else args.tag
        found = new_findings(repo, args.base, args.head, tag, ruff)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, ImportError, tarfile.TarError) as exc:
        print(f"static-checks: COULD NOT RUN: {exc}")
        return 2
    if not found:
        print(f"static-checks: OK (the merge introduces no new {RULE})")
        return 0
    print(f"static-checks: FAILED: the merge introduces {sum(n for _p, _m, n in found)} undefined name(s):")
    for path, message, count in found[:MAX_LISTED]:
        print(f"  {path}: {message}" + (f" (x{count})" if count > 1 else ""))
    if len(found) > MAX_LISTED:
        print(f"  ... and {len(found) - MAX_LISTED} more")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
