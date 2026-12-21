#!/usr/bin/env python3
"""Lockfile source pre-check for an upstream release merge (pinned, stdlib only).

An upstream merge that hand-resolves or textually merges a lockfile can point a dependency at a
git repository, a bare URL, a path, or a non-default package index without any review seeing it.
This checks the lockfiles in the merged commit against the pre-merge base and the upstream tag:
a source that is not a plain PyPI / npm-registry dependency and that neither side already had is a
failure. Sources the tag itself adds are the release's own decision and pass; sources the base
already had are the fork's existing pins and pass.

  lockfile_check.py --repo DIR --base REV --head REV [--tag TAG]

Exit 0: no new foreign sources. Exit 1: violations listed. Exit 2: the check could not run.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

LOCKFILES = ("uv.lock", "pnpm-lock.yaml")
PYPI_REGISTRY = "https://pypi.org/simple"
NPX_REGISTRY_HOSTS = ("registry.npmjs.org",)

_UV_SOURCE = re.compile(r"^\s*source\s*=\s*\{([^}]*)\}\s*$", re.MULTILINE)
_UV_KV = re.compile(r'(\w+)\s*=\s*"([^"]*)"')


def uv_sources(text: str) -> set[tuple[str, str]]:
    """Every ``source = { kind = "value" }`` pair in a uv.lock."""
    out: set[tuple[str, str]] = set()
    for block in _UV_SOURCE.finditer(text):
        for key, value in _UV_KV.findall(block.group(1)):
            out.add((key, value))
    return out


def _uv_foreign(source: tuple[str, str]) -> bool:
    kind, value = source
    if kind == "registry":
        return value.rstrip("/") != PYPI_REGISTRY
    return True


_PNPM_REF = re.compile(
    r"(git\+[^\s'\",}]+|ssh://[^\s'\",}]+|https?://[^\s'\",}]+|file:[^\s'\",}]+|link:[^\s'\",}]+"
    r"|portal:[^\s'\",}]+|github:[^\s'\",}]+)"
)
_PNPM_RESOLUTION = re.compile(r"^\s+resolution:\s*\{([^}]*)\}\s*$", re.MULTILINE)
_PNPM_RES_ENTRY = re.compile(r"(\w+):\s*([^,}]+)")
_PNPM_KEY = re.compile(r"^\s{2}(\S+):\s*$", re.MULTILINE)


def pnpm_sources(text: str) -> set[tuple[str, str]]:
    """Direct (non-registry) references in a pnpm-lock.yaml: URLs, git/file/link specs, extra
    resolution fields (tarball, directory, type) and package keys carrying a protocol."""
    out: set[tuple[str, str]] = set()
    for match in _PNPM_REF.finditer(text):
        out.add(("ref", match.group(1)))
    for match in _PNPM_RESOLUTION.finditer(text):
        for key, value in _PNPM_RES_ENTRY.findall(match.group(1)):
            if key != "integrity":
                out.add(("resolution:" + key, value.strip()))
    for match in _PNPM_KEY.finditer(text):
        key = match.group(1)
        if any(proto in key for proto in ("git+", "github:", "https://", "http://", "file:", "link:", "portal:")):
            out.add(("package", key))
    return out


def _pnpm_foreign(source: tuple[str, str]) -> bool:
    kind, value = source
    if kind == "ref":
        return not any(value.startswith(f"https://{host}/") for host in NPX_REGISTRY_HOSTS)
    return True


SOURCES: dict[str, tuple[Callable[[str], set[tuple[str, str]]], Callable[[tuple[str, str]], bool]]] = {
    "uv.lock": (uv_sources, _uv_foreign),
    "pnpm-lock.yaml": (pnpm_sources, _pnpm_foreign),
}


def _normalize(name: str, source: tuple[str, str]) -> str:
    kind, value = source
    if name == "uv.lock":
        return f'{kind}="{value}"'
    return f"{kind}:{value}"


def check_content(contents: dict[str, dict[str, str | None]]) -> list[str]:
    """Violations for ``{lockfile: {"base": text|None, "tag": text|None, "merged": text|None}}``."""
    violations: list[str] = []
    for name, sides in contents.items():
        parser, foreign = SOURCES[name]
        merged = sides.get("merged")
        if merged is None:
            continue
        markers = [i + 1 for i, line in enumerate(merged.splitlines()) if re.match(r"^(<{7}|={7}|>{7})( |$)", line)]
        if markers:
            violations.append(f"{name}: conflict marker(s) left at line(s) {', '.join(map(str, markers[:5]))}")
            continue
        base_src = parser(sides.get("base") or "")
        tag_src = parser(sides.get("tag") or "")
        merged_src = parser(merged)
        # A foreign source the tag carries is the release's own and one the base carries is the
        # fork's existing pin; only a foreign source that neither side had belongs to the merge.
        for source in sorted(merged_src - base_src - tag_src):
            if foreign(source):
                violations.append(f"{name}: new non-registry source {_normalize(name, source)}")
    return sorted(dict.fromkeys(violations))


def git_show(repo: Path, rev: str, path: str) -> str | None:
    if not rev:
        return None
    proc = subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), "show", f"{rev}:{path}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120, check=False,
        stdin=subprocess.DEVNULL,
    )
    return proc.stdout if proc.returncode == 0 else None


def check(repo: Path, base: str, merged: str, tag: str = "") -> list[str]:
    tag_ref = tag
    if tag and not tag.startswith("refs/"):
        tag_ref = f"refs/tags/{tag}"
    contents: dict[str, dict[str, str | None]] = {}
    for name in LOCKFILES:
        merged_text = git_show(repo, merged, name)
        if merged_text is None:
            continue
        contents[name] = {
            "base": git_show(repo, base, name),
            "tag": git_show(repo, tag_ref, name) if tag_ref else None,
            "merged": merged_text,
        }
    return check_content(contents)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=".")
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--tag", default="")
    args = parser.parse_args(argv)
    try:
        head = args.head
        proc = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", args.repo, "rev-parse", "--verify", f"{head}^{{commit}}"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False,
                              stdin=subprocess.DEVNULL)
        if proc.returncode == 0:
            head = proc.stdout.strip()
        violations = check(Path(args.repo).resolve(), args.base, head, args.tag)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"lockfile-check: COULD NOT RUN: {exc}")
        return 2
    if not violations:
        print("lockfile-check: OK (no new foreign sources in uv.lock, pnpm-lock.yaml)")
        return 0
    print(f"lockfile-check: FAILED: the merge adds {len(violations)} foreign lockfile source(s):")
    for line in violations[:40]:
        print(f"  {line}")
    if len(violations) > 40:
        print(f"  ... and {len(violations) - 40} more")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
