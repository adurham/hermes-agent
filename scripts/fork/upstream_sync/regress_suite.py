#!/usr/bin/env python3
"""Per-test regression comparison for the upstream-release sync (stdlib only, pinned).

Runs a checkout's whole test suite one file per pytest process (the repo's own isolation
model), records one outcome per test from pytest's junit XML, and diffs a merged tree
against its pre-merge base:

    regress_suite.py run     --repo DIR --python PY --out DIR   # one tree -> results.json
    regress_suite.py compare --base RES --merged RES [--removed-files F ...]  # -> report JSON

A *regression* is a test that passed on the base and is anything else on the merged tree
(failed, error, skipped, xfailed, crashed, timed out, or missing). Tests that fail on both
sides are ignored. The orchestrator (regress_check.py) reruns each candidate before it counts.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PASSED = "passed"
NOT_RUN = "not-run"
OUTCOME_BAD = {"failed", "error", "skipped", "xfailed", "crash", "timeout", NOT_RUN}


def discover_files(repo: Path, python: str) -> list[str]:
    """The repo's own selection of test files; falls back to a plain glob for tiny trees."""
    runner = repo / "scripts" / "run_tests_parallel.py"
    if runner.is_file():
        proc = subprocess.run(
            [python, str(runner), "--generate-slices", "1"],
            cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300, check=False,
            env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "LANG": "C.UTF-8"},
        )
        if proc.returncode == 0:
            try:
                matrix = json.loads(proc.stdout.strip().splitlines()[-1])
                files: list[str] = []
                for entry in matrix.get("slice", []):
                    files.extend(f for f in str(entry.get("files", "")).split(":") if f)
                if files:
                    return sorted(dict.fromkeys(files))
            except (ValueError, IndexError, AttributeError):
                pass
    return sorted(str(p.relative_to(repo)) for p in (repo / "tests").rglob("test_*.py"))


def parse_junit(path: Path) -> list[tuple[str, str, str]]:
    """[(file, test id, outcome)] from one junit XML file (empty when it cannot be read)."""
    out: list[tuple[str, str, str]] = []
    try:
        data = path.read_bytes()
        # pytest wrote this file moments ago in a sandboxed scratch dir and never emits a DTD;
        # refuse any document that declares one, so entity expansion cannot happen.
        if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
            return out
        root = ET.fromstring(data)  # noqa: S314 - DTD-free, locally produced junit XML
    except (ET.ParseError, OSError):
        return out
    for case in root.iter("testcase"):
        tid = f"{case.get('classname', '')}::{case.get('name', '')}"
        outcome = PASSED
        for child in case:
            if child.tag == "failure":
                outcome = "failed"
            elif child.tag == "error":
                outcome = "error"
            elif child.tag == "skipped":
                kind = f"{child.get('type', '')} {child.get('message', '')}".lower()
                outcome = "xfailed" if "xfail" in kind else "skipped"
        out.append((case.get("file", ""), tid, outcome))
    return out


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)  # windows-footgun: ok -- POSIX-only pinned worker (bwrap, systemd)
    except (OSError, ProcessLookupError):
        pass


def _module_of(rel: str) -> str:
    return rel.removesuffix(".py").replace("/", ".")


def run_group(repo: Path, python: str, rels: list[str], scratch: Path, timeout: float
              ) -> tuple[dict[str, dict[str, str]], str]:
    """One pytest process over ``rels``; returns ({file: {test id: outcome}}, status).

    Status is ``ok``, ``timeout`` or ``rc=N`` (no junit written: the process crashed).
    """
    work = Path(tempfile.mkdtemp(prefix="g-", dir=scratch))
    xml = work / "result.xml"
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "TZ": "UTC",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONHASHSEED": "0",
        "PYTHONUTF8": "1",
        "PYTEST_DEBUG_TEMPROOT": str(work),
        "TMPDIR": str(work),
    }
    argv = [python, "-m", "pytest", *rels, "-q", "--tb=no", "-p", "no:cacheprovider",
            "--continue-on-collection-errors", "-o", "junit_family=xunit1", f"--junitxml={xml}"]
    status = "ok"
    console = work / "console.txt"
    try:
        with console.open("wb") as sink:
            proc = subprocess.Popen(  # argv is fixed; the interpreter is the pinned test env
                argv, cwd=repo, env=env, stdout=sink, stderr=subprocess.STDOUT,
                start_new_session=True,
            )
    except OSError:
        shutil.rmtree(work, ignore_errors=True)
        return {rel: {f"{rel}::<file>": "crash"} for rel in rels}, "spawn-failed"
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        status = "timeout"
    finally:
        _kill_group(proc)
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    rows = parse_junit(xml)
    tail = ""
    if status == "ok" and not rows and proc.returncode not in (0, 5):
        try:
            tail = console.read_text(encoding="utf-8-sig", errors="replace").strip()[-300:]
        except OSError:
            tail = ""
    shutil.rmtree(work, ignore_errors=True)
    by_file: dict[str, dict[str, str]] = {rel: {} for rel in rels}
    modules = {_module_of(rel): rel for rel in rels}
    for file, tid, outcome in rows:
        tid = tid.replace(str(repo), "<repo>")  # parametrized ids can embed the tree path
        rel = file if file in by_file else ""
        if not rel:
            parts = tid.split("::", 1)[0].split(".")
            for end in range(len(parts), 0, -1):
                rel = modules.get(".".join(parts[:end]), "")
                if rel:
                    break
        if not rel:
            continue
        prior = by_file[rel].get(tid)
        if prior is None or prior == PASSED:  # keep the worst of setup/call/teardown rows
            by_file[rel][tid] = outcome
    if status == "ok" and not rows and proc.returncode not in (0, 5):
        status = f"rc={proc.returncode} {tail}".strip()
    return by_file, status


def run_file(repo: Path, python: str, rel: str, scratch: Path, timeout: float) -> tuple[dict[str, str], str]:
    """One test file in its own pytest process (the isolated path used for reruns)."""
    by_file, status = run_group(repo, python, [rel], scratch, timeout)
    results = by_file.get(rel, {})
    if status == "timeout":
        results.setdefault(f"{rel}::<file>", "timeout")
    elif status != "ok" and not results:
        results[f"{rel}::<file>"] = "crash"
    return results, status


def _bad(results: dict[str, str]) -> bool:
    return any(v in ("failed", "error", "crash", "timeout") for v in results.values())


def run_suite(repo: Path, python: str, out: Path, *, jobs: int, file_timeout: float, budget: float,
              batch: int = 25, files: list[str] | None = None) -> dict:
    """Run every file in batches of ``batch`` per pytest process; any file with a bad outcome is
    rerun alone, so noise from sharing a process never reaches the comparison.

    Progress is appended to progress.jsonl so an interrupted run resumes where it stopped.
    """
    out.mkdir(parents=True, exist_ok=True)
    scratch = out / "scratch"
    scratch.mkdir(exist_ok=True)
    files = files if files is not None else discover_files(repo, python)
    progress = out / "progress.jsonl"
    results: dict[str, str] = {}
    origin: dict[str, str] = {}
    file_status: dict[str, str] = {}
    if progress.is_file():
        for line in progress.read_text(encoding="utf-8-sig").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("status") == NOT_RUN or rec.get("file") not in files:
                continue
            results.update(rec["results"])
            origin.update(dict.fromkeys(rec["results"], rec["file"]))
            file_status[rec["file"]] = rec["status"]
    started = time.monotonic()
    deadline = started + budget
    lock = threading.Lock()
    todo = [f for f in files if f not in file_status]
    groups = [todo[i:i + max(1, batch)] for i in range(0, len(todo), max(1, batch))]

    def record(rel: str, res: dict[str, str], status: str) -> None:
        with lock:
            results.update(res)
            origin.update(dict.fromkeys(res, rel))
            file_status[rel] = status
            with progress.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"file": rel, "status": status, "results": res}) + "\n")

    def one(group: list[str]) -> None:
        if time.monotonic() > deadline:
            with lock:
                file_status.update(dict.fromkeys(group, NOT_RUN))
            return
        by_file, status = run_group(repo, python, group, scratch, max(file_timeout, 60.0 * len(group)))
        for rel in group:
            res = by_file.get(rel, {})
            if status != "ok" or _bad(res):
                res, st = run_file(repo, python, rel, scratch, file_timeout)
                record(rel, res, st)
            else:
                record(rel, res, "ok")

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        list(pool.map(one, groups))
    shutil.rmtree(scratch, ignore_errors=True)
    not_run = sorted(f for f, s in file_status.items() if s == NOT_RUN)
    summary = {
        "files": len(files),
        "files_not_run": len(not_run),
        "tests": len(results),
        "passed": sum(1 for v in results.values() if v == PASSED),
        "wall_s": round(time.monotonic() - started, 1),
        "incomplete": bool(not_run),
        "timeouts": sorted(f for f, s in file_status.items() if s == "timeout"),
    }
    payload = {"summary": summary, "results": results, "origin": origin, "file_status": file_status, "not_run": not_run}
    tmp = out / "results.json.tmp"
    tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    tmp.replace(out / "results.json")
    return summary


def recheck(repo: Path, python: str, files: list[str], times: int, scratch: Path,
            file_timeout: float, jobs: int) -> dict[str, list[dict[str, str]]]:
    """Run each file alone ``times`` times; {file: [results of run 1, run 2, ...]}."""
    scratch.mkdir(parents=True, exist_ok=True)
    out: dict[str, list[dict[str, str]]] = {rel: [] for rel in files}
    lock = threading.Lock()

    def one(rel: str) -> None:
        for _ in range(times):
            res, _status = run_file(repo, python, rel, scratch, file_timeout)
            with lock:
                out[rel].append(res)

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        list(pool.map(one, files))
    shutil.rmtree(scratch, ignore_errors=True)
    return out


def compare(base: dict, merged: dict, *, removed_files: frozenset[str] = frozenset()) -> dict:
    """Diff two results payloads (see run_suite). Pure function; no I/O."""
    b, m = base["results"], merged["results"]
    origin = base.get("origin", {})
    unknown_files = set(base.get("not_run", [])) | set(merged.get("not_run", []))
    regressions, newly_skipped, removed, unknown, fixed = [], [], [], [], 0
    for tid, was in b.items():
        now = m.get(tid)
        if was != PASSED:
            if now == PASSED:
                fixed += 1
            continue
        if now == PASSED:
            continue
        src = origin.get(tid, "")
        if src in unknown_files:
            unknown.append(tid)
        elif now is None:
            if src in removed_files:
                removed.append(tid)
            else:
                regressions.append({"id": tid, "file": src, "base": was, "merged": "missing"})
        elif now in ("skipped", "xfailed"):
            newly_skipped.append({"id": tid, "file": src, "base": was, "merged": now})
        else:
            regressions.append({"id": tid, "file": src, "base": was, "merged": now})
    # A module that no longer imports shows as one "::<dotted.module>" error row, not as failing tests;
    # one the base collected fine is a regression however the tests under it are accounted for.
    collection_errors = []
    for tid, now in m.items():
        if tid.startswith("::") and now in ("error", "crash") and b.get(tid) not in ("error", "crash"):
            src = merged.get("origin", {}).get(tid, "")
            collection_errors.append({"id": tid, "file": src, "base": "collected", "merged": "collection-error"})
    regressions.extend(collection_errors)
    incomplete = bool(base["summary"].get("incomplete") or merged["summary"].get("incomplete"))
    if regressions:
        verdict = "regression"
    elif newly_skipped:
        verdict = "regression-skips"
    elif incomplete:
        verdict = "incomplete"
    else:
        verdict = "clean"
    return {
        "verdict": verdict,
        "regressions": sorted(regressions, key=lambda r: r["id"]),
        "newly_skipped": sorted(newly_skipped, key=lambda r: r["id"]),
        "removed": sorted(removed),
        "unknown": sorted(unknown),
        "collection_errors": sorted(e["id"] for e in collection_errors),
        "fixed": fixed,
        "base": base["summary"],
        "merged": merged["summary"],
    }


CI_TEST_PREFIXES = ("tests/ci/",)  # assert on .github, which every merge restores from the base on purpose


def triage(suspects: list[dict], changed_files: frozenset[str],
           broken_files: frozenset[str] = frozenset()) -> dict[str, list[dict]]:
    """Split suspects into those worth a rerun and those the merge itself explains.

    - ``upstream_changed``: the test is missing/skipped on the merged tree and its file differs
      from the base, so the release renamed, parametrized or removed it;
    - ``ci_preserved``: the test asserts on CI config and lives under ``tests/ci/`` (the merge
      keeps the fork's ``.github`` while the release's test expects its own).
    Neither excuse applies to a file the merged tree failed to import (``broken_files``): a module that
    stopped collecting is how the one real v1.0.7 break looked, and "the file changed" would hide it.
    Everything else stays a suspect.
    """
    out: dict[str, list[dict]] = {"suspects": [], "upstream_changed": [], "ci_preserved": []}
    for rec in suspects:
        file = rec.get("file", "")
        if file in broken_files or rec["merged"] == "collection-error":
            out["suspects"].append(rec)
        elif file.startswith(CI_TEST_PREFIXES):
            out["ci_preserved"].append(rec)
        elif rec["merged"] in ("missing", "skipped", "xfailed") and file in changed_files:
            out["upstream_changed"].append(rec)
        else:
            out["suspects"].append(rec)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run")
    run.add_argument("--repo", required=True)
    run.add_argument("--python", default=sys.executable)
    run.add_argument("--out", required=True)
    run.add_argument("--jobs", type=int, default=12)
    run.add_argument("--file-timeout", type=float, default=600.0)
    run.add_argument("--budget", type=float, default=5400.0)
    run.add_argument("--batch", type=int, default=25)
    run.add_argument("--files", nargs="*", default=None, help="Only these files (smoke tests).")
    rck = sub.add_parser("recheck")
    rck.add_argument("--repo", required=True)
    rck.add_argument("--python", default=sys.executable)
    rck.add_argument("--out", required=True)
    rck.add_argument("--files", nargs="+", required=True)
    rck.add_argument("--times", type=int, default=1)
    rck.add_argument("--jobs", type=int, default=8)
    rck.add_argument("--file-timeout", type=float, default=600.0)
    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("--base", required=True)
    cmp_.add_argument("--merged", required=True)
    cmp_.add_argument("--removed-files", nargs="*", default=[])
    args = parser.parse_args(argv)
    if args.cmd == "run":
        summary = run_suite(Path(args.repo), args.python, Path(args.out), jobs=args.jobs,
                            file_timeout=args.file_timeout, budget=args.budget, batch=args.batch,
                            files=list(args.files) if args.files else None)
        print(json.dumps(summary, sort_keys=True))
        return 0
    if args.cmd == "recheck":
        out_path = Path(args.out)
        data = recheck(Path(args.repo), args.python, list(args.files), args.times,
                       out_path.parent / "recheck-scratch", args.file_timeout, args.jobs)
        out_path.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
        return 0
    base = json.loads(Path(args.base).read_text(encoding="utf-8-sig"))
    merged = json.loads(Path(args.merged).read_text(encoding="utf-8-sig"))
    print(json.dumps(compare(base, merged, removed_files=frozenset(args.removed_files)), indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
