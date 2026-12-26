#!/usr/bin/env python3
"""Detached worker for the upstream-release sync's regression check (pinned, stdlib only).

Builds the merged tree exactly as the land path would (same conflict resolution, unsigned,
never pushed), runs the whole suite on the pre-merge base and on the merged tree with
``regress_suite.py`` (each inside a bwrap sandbox: no network, no ~/.ssh, no home secrets),
reruns every suspected regression to filter flakes, and writes one ``report.json``.

The driver starts this as a transient systemd unit and polls ``report.json``; the worker never
touches the driver's state, the staging checkout, or any remote.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import lockfile_check
import provision
import regress_suite
import sync_upstream_release as drv

MAX_RECHECK_FILES = 150
RECHECK_MERGED_RUNS = 2
RECHECK_BASE_RUNS = 1


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def git(repo: Path, *args: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(repo), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, check=False)


def resolution_hash(state_dir: Path, tag: str, sha: str, base: str) -> str:
    rjson = state_dir / "resolutions" / f"{tag}__{sha[:12]}__{base[:12]}" / "resolution.json"
    try:
        return hashlib.sha256(rjson.read_bytes()).hexdigest()[:10]
    except OSError:
        return "none"


def report_id(state_dir: Path, tag: str, sha: str, base: str) -> str:
    return f"{tag}__{sha[:12]}__{base[:12]}__{resolution_hash(state_dir, tag, sha, base)}"


def base_testenv(staging: Path, work: Path, base: str, tag: str, state_dir: Path) -> tuple[str, str]:
    """(test interpreter for the base tree, "") or ("", error), built from a clone of its own.

    Borrowing the staging checkout's environment does not survive a run: pm retires it when anything
    provisions in that checkout (an acked land), and its pooled layout leaves none there at all.
    """
    envbase = work / "envbase"
    if not envbase.exists():
        cloned = clone_at(staging, envbase, base)
        if cloned:
            return "", f"base environment clone: {cloned}"
    prov = provision.provision_testenv(envbase, tag=tag, state_dir=state_dir)
    if not prov.get("ok"):
        return "", f"base test environment: {prov.get('error')}"
    return str(prov["test_python"]), ""


def install_dir_of(python: str) -> Path | None:
    """The ``~/.hermes/installs/<key>`` directory a provisioned interpreter lives under."""
    home = Path(os.environ.get("HOME", str(Path.home())))
    try:
        # abspath, not resolve(): a venv's python is a symlink into ~/.hermes/tools.
        rel = Path(os.path.abspath(python)).relative_to(home / ".hermes" / "installs")
    except (OSError, ValueError):
        return None
    return home / ".hermes" / "installs" / rel.parts[0] if rel.parts else None


def sandbox_argv(argv: list[str], *, work: Path, staging: Path,
                 extra_installs: list[Path] | None = None) -> list[str] | None:
    """bwrap wrapper: read-only host, empty home, no network, only ``work`` writable."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return None
    home = Path(os.environ.get("HOME", str(Path.home())))
    key = hashlib.sha256(str(staging.resolve()).encode("utf-8")).hexdigest()[:16]
    install = home / ".hermes" / "installs" / key
    args = [bwrap, "--die-with-parent", "--unshare-net", "--unshare-pid", "--ro-bind", "/", "/",
            "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp", "--tmpfs", str(home)]  # no-tmp: ok
    cur = home
    for part in work.resolve().parent.relative_to(home).parts if work.resolve().is_relative_to(home) else ():
        cur = cur / part
        args += ["--dir", str(cur)]
    # The suite's conftest keeps its base temp root under /var/tmp; give it a disk-backed dir
    # inside the work tree (not tmpfs, which would count against the unit's memory limit).
    vartmp = work.resolve() / "vartmp"
    (vartmp / "home").mkdir(parents=True, exist_ok=True)
    # Test runner slots live in the user's runtime dir, which the read-only root would otherwise block.
    if Path("/run/user").is_dir():
        args += ["--tmpfs", "/run/user", "--dir", f"/run/user/{os.getuid()}"]  # windows-footgun: ok -- bwrap only
    args += ["--bind", str(work.resolve()), str(work.resolve()), "--bind", str(vartmp), "/var/tmp",
             "--dir", str(home / ".hermes"), "--dir", str(home / ".hermes" / "installs"),
             "--ro-bind", str(HERE), str(HERE)]
    tools = home / ".hermes" / "tools"
    if tools.is_dir():
        args += ["--ro-bind", str(tools), str(tools)]
    installs = [install] + [p for p in (extra_installs or []) if p is not None]
    seen: set[Path] = set()
    for path in installs:
        if path in seen or not path.is_dir():
            continue
        seen.add(path)
        args += ["--ro-bind", str(path), str(path)]
    # HOME is outside ~/.hermes: the trees live under it, and the suite's real-home guard refuses
    # any I/O there, so hundreds of tests failed on both sides and could never show a regression.
    env = {"PATH": os.environ.get("PATH", ""), "HOME": "/var/tmp/home", "LANG": "C.UTF-8",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    args += ["--clearenv"]
    for k, v in env.items():
        args += ["--setenv", k, v]
    return args + ["--", *argv]


def run_suite_cmd(label: str, argv: list[str], *, work: Path, staging: Path, sandbox: bool, log: Path,
                  timeout: float, extra_installs: list[Path] | None = None) -> int:
    if sandbox:
        wrapped = sandbox_argv(argv, work=work, staging=staging, extra_installs=extra_installs)
        if wrapped is None:
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"{now()} {label}: bwrap unavailable\n")
            return 127
        argv = wrapped
    with log.open("a", encoding="utf-8") as fh:
        fh.write(f"{now()} {label}: start\n")
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, check=False, start_new_session=True)
    except subprocess.TimeoutExpired:
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{now()} {label}: timed out after {timeout:.0f}s\n")
        return 124
    with log.open("a", encoding="utf-8") as fh:
        fh.write(f"{now()} {label}: rc={proc.returncode} {proc.stdout.strip()[-300:]} {proc.stderr.strip()[-300:]}\n")
    return proc.returncode


def build_merged(staging: Path, merged: Path, state_dir: Path, tag: str, sha: str, base: str) -> tuple[str, str]:
    """Merge ``tag`` into a scratch clone of the staging repo the way the land path does.

    Returns ("", merged_head) on success or (error kind, "").
    """
    ns = drv.parse_args(["--repo", str(merged), "--live-repo", str(staging), "--state-dir", str(state_dir),
                         "--branch", "main", "--mode", "report"])
    sync = drv.Sync(ns)
    classified = sync.classify(base, sha)
    if classified is None:
        return "merge-tree", ""
    tier, conflicts = classified
    sync._current_conflicts = conflicts
    sync._resolution = None
    if tier == 2:
        needs = sync._agent_conflicts(conflicts)
        resolution = sync._load_resolution(tag, sha, base, conflicts) if needs else None
        if needs and resolution is None:
            return "no-resolution", ""
        sync._resolution = resolution
    err = sync._merge_and_commit(tag, None, base, sha, sign=False)
    if err:
        return err, ""
    return "", git(merged, "rev-parse", "HEAD").stdout.strip()


def clone_at(staging: Path, dest: Path, rev: str) -> str:
    """Independent copy of the staging repo checked out at ``rev``; "" on success, else the error.

    ``--no-hardlinks``: the staging objects can belong to another account, and the sandbox only
    sees ``work``, so the clone must be self-contained.
    """
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    proc = subprocess.run(["git", "clone", "-q", "--local", "--no-hardlinks", "--no-checkout", str(staging), str(dest)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, timeout=1800)
    if proc.returncode != 0:
        return f"clone failed: {proc.stderr.strip()[-200:]}"
    co = git(dest, "checkout", "-q", "--detach", rev)
    return "" if co.returncode == 0 else f"checkout {rev[:12]} failed: {co.stderr.strip()[-200:]}"


def confirm(compare: dict, rechecks_merged: dict, rechecks_base: dict) -> dict:
    """Split suspected regressions into confirmed / flaky / base-unstable using the reruns."""
    confirmed, flaky, base_unstable = [], [], []
    for reg in compare["regressions"] + compare["newly_skipped"]:
        rel = reg.get("file", "")
        merged_runs = rechecks_merged.get(rel)
        base_runs = rechecks_base.get(rel)
        if merged_runs is None or base_runs is None:
            confirmed.append({**reg, "note": "not rechecked"})
            continue
        tid = reg["id"]
        if reg["merged"] == "collection-error":
            if not any(run.get(tid) in ("error", "crash") for run in merged_runs):
                flaky.append(reg)  # imported fine on the rerun
            elif any(run.get(tid) in ("error", "crash") for run in base_runs):
                base_unstable.append(reg)
            else:
                confirmed.append(reg)
            continue
        if any(run.get(tid) == regress_suite.PASSED for run in merged_runs):
            flaky.append(reg)
        elif not any(run.get(tid) == regress_suite.PASSED for run in base_runs):
            base_unstable.append(reg)
        else:
            confirmed.append(reg)
    return {"confirmed": confirmed, "flaky": flaky, "base_unstable": base_unstable}


def verdict_for(confirmed: list[dict], compare: dict) -> str:
    if any(r["merged"] not in ("skipped", "xfailed") for r in confirmed):
        return "regression"
    if confirmed:
        return "regression-skips"
    return "incomplete" if (compare["base"].get("incomplete") or compare["merged"].get("incomplete")) else "clean"


def prepare_deps(merged: Path, staging: Path, state_dir: Path, base: str, merged_head: str, tag: str,
                 python: str, report: dict) -> tuple[dict | None, str]:
    """Lockfile source check and dependency provisioning for the merged tree.

    Returns (``{"merged_python": ...}``, "") or (None, error) when the merge must not run the suite.
    """
    changed = frozenset(git(merged, "diff", "--name-only", base, merged_head).stdout.split())
    report["dependency_inputs_changed"] = provision.python_deps_changed(changed)
    report["node_deps_changed"] = provision.node_deps_changed(changed)
    violations = lockfile_check.check(staging, base, merged_head, tag)
    if violations:
        report["lockfile_violations"] = violations[:40]
        return None, "lockfile sources: " + "; ".join(violations[:6])
    merged_python = python
    if report["dependency_inputs_changed"]:
        prov = provision.provision_testenv(merged, tag=tag, state_dir=state_dir)
        if not prov.get("ok"):
            return None, f"dependency provisioning: {prov.get('error')}"
        merged_python = str(prov["test_python"])
        report["merged_test_python"] = merged_python
        report["merged_install_dir"] = str(prov.get("install_dir", ""))
        provision.gc_installs(state_dir, keep=[str(prov.get("key", ""))])
    else:
        report["merged_test_python"] = merged_python
    if report["node_deps_changed"]:
        pnpm = provision.provision_pnpm(merged)
        if not pnpm.get("ok"):
            return None, f"pnpm provisioning: {pnpm.get('error')}"
    report["base_test_python"] = python
    return {"changed": changed, "merged_python": merged_python}, ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--staging", required=True)
    parser.add_argument("--state-dir", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--tag-sha", required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--python", default="")
    parser.add_argument("--jobs", type=int, default=12)
    parser.add_argument("--batch", type=int, default=25)
    parser.add_argument("--file-timeout", type=float, default=600.0)
    parser.add_argument("--suite-timeout", type=float, default=14400.0)  # v1.1.1 merged ran out of 9000
    parser.add_argument("--sandbox", choices=["on", "off"], default="on")
    parser.add_argument("--keep-trees", action="store_true")
    args = parser.parse_args(argv)

    staging, state_dir = Path(args.staging), Path(args.state_dir)
    tag, sha, base = args.tag, args.tag_sha, args.base
    rid = report_id(state_dir, tag, sha, base)
    work = state_dir / "regress" / rid
    work.mkdir(parents=True, exist_ok=True)
    log = work / "worker.log"
    sandbox = args.sandbox == "on"
    python = args.python
    report: dict = {"id": rid, "tag": tag, "sha": sha, "base": base, "started": now(), "mode": "report-only"}
    _write(work / "status.json", {"state": "running", "pid": os.getpid(), "started": report["started"]})

    def finish(verdict: str, **extra: object) -> int:
        report.update({"verdict": verdict, "finished": now(), **extra})
        _write(work / "report.json", report)
        _write(work / "status.json", {"state": "done", "finished": report["finished"], "verdict": verdict})
        if not args.keep_trees:
            for sub in ("base", "merged", "envbase"):
                shutil.rmtree(work / sub, ignore_errors=True)
        return 0

    if not python:
        python, err = base_testenv(staging, work, base, tag, state_dir)
        if err:
            return finish("provision_error", error=err)
    if not Path(python).is_file():
        return finish("error", error="no test environment for the base tree")
    merged, base_tree = work / "merged", work / "base"
    cloned = clone_at(staging, merged, base)
    if cloned:
        return finish("error", error=f"merged tree: {cloned}")
    err, merged_head = build_merged(staging, merged, state_dir, tag, sha, base)
    if err:
        if err.startswith("provision-error"):
            return finish("provision_error", error=f"merge: {err}")
        return finish("error", error=f"merge: {err}")
    report["merged_head"] = merged_head
    deps, derr = prepare_deps(merged, staging, state_dir, base, merged_head, tag, python, report)
    if deps is None:
        return finish("provision_error", error=derr)
    changed = deps["changed"]
    removed = git(merged, "diff", "--name-only", "--diff-filter=D", base, merged_head).stdout.split()
    base_python = python
    merged_python = str(deps["merged_python"])
    extra_installs = [d for p in (base_python, merged_python) if (d := install_dir_of(p)) is not None]

    cache_dir = state_dir / "regress" / "baseline"
    cache_dir.mkdir(parents=True, exist_ok=True)
    env_id = Path(base_python).parents[1].parent.name
    cached = cache_dir / f"{base[:12]}__{env_id}.json"
    suite = HERE / "regress_suite.py"
    if cached.is_file():
        base_res = json.loads(cached.read_text(encoding="utf-8-sig"))
        report["baseline"] = "cached"
    else:
        cloned = clone_at(staging, base_tree, base)
        if cloned:
            return finish("error", error=f"base tree: {cloned}")
        rc = run_suite_cmd("base suite", ["/usr/bin/python3", str(suite), "run", "--repo", str(base_tree),
                           "--python", base_python, "--out", str(work / "out-base"), "--jobs", str(args.jobs),
                           "--batch", str(args.batch), "--file-timeout", str(args.file_timeout),
                           "--budget", str(args.suite_timeout)],
                           work=work, staging=staging, sandbox=sandbox, log=log, timeout=args.suite_timeout + 600,
                           extra_installs=extra_installs)
        if rc != 0 or not (work / "out-base" / "results.json").is_file():
            return finish("error", error=f"base suite failed (rc={rc})")
        base_res = json.loads((work / "out-base" / "results.json").read_text(encoding="utf-8-sig"))
        if not base_res["summary"].get("incomplete"):
            shutil.copyfile(work / "out-base" / "results.json", cached)
        report["baseline"] = "fresh"
    rc = run_suite_cmd("merged suite", ["/usr/bin/python3", str(suite), "run", "--repo", str(merged),
                       "--python", merged_python, "--out", str(work / "out-merged"), "--jobs", str(args.jobs),
                       "--batch", str(args.batch), "--file-timeout", str(args.file_timeout),
                       "--budget", str(args.suite_timeout)],
                       work=work, staging=staging, sandbox=sandbox, log=log, timeout=args.suite_timeout + 600,
                       extra_installs=extra_installs)
    if rc != 0 or not (work / "out-merged" / "results.json").is_file():
        return finish("error", error=f"merged suite failed (rc={rc})")
    merged_res = json.loads((work / "out-merged" / "results.json").read_text(encoding="utf-8-sig"))

    cmp_ = regress_suite.compare(base_res, merged_res, removed_files=frozenset(removed))
    broken = frozenset(e["file"] for e in cmp_["regressions"] if e["merged"] == "collection-error" and e.get("file"))
    sorted_out = regress_suite.triage(cmp_["regressions"] + cmp_["newly_skipped"], changed, broken)
    suspects = sorted_out["suspects"]
    cmp_["regressions"] = [r for r in suspects if r["merged"] not in ("skipped", "xfailed")]
    cmp_["newly_skipped"] = [r for r in suspects if r["merged"] in ("skipped", "xfailed")]
    report["upstream_changed"] = [r["id"] for r in sorted_out["upstream_changed"]][:200]
    report["ci_preserved"] = [r["id"] for r in sorted_out["ci_preserved"]][:200]
    files = sorted({r["file"] for r in suspects if r.get("file")})
    summary = {"base": cmp_["base"], "merged": cmp_["merged"], "fixed": cmp_["fixed"],
               "removed": len(cmp_["removed"]), "unknown": len(cmp_["unknown"]), "suspects": len(suspects),
               "upstream_changed": len(sorted_out["upstream_changed"]), "ci_preserved": len(sorted_out["ci_preserved"])}
    if len(files) > MAX_RECHECK_FILES:
        return finish("regression", summary=summary, note=f"{len(files)} files regressed; not rechecked",
                      confirmed=suspects[:200], flaky=[], base_unstable=[])
    rechecks: dict[str, dict] = {"merged": {}, "base": {}}
    if files:
        if not base_tree.exists() and clone_at(staging, base_tree, base):
            return finish("error", error="clone for base recheck failed", summary=summary)
        for label, tree, times in (("merged", merged, RECHECK_MERGED_RUNS), ("base", base_tree, RECHECK_BASE_RUNS)):
            out_json = work / f"recheck-{label}.json"
            tree_python = merged_python if label == "merged" else base_python
            run_suite_cmd(f"recheck {label}", ["/usr/bin/python3", str(suite), "recheck", "--repo", str(tree),
                          "--python", tree_python, "--out", str(out_json), "--times", str(times),
                          "--jobs", str(min(args.jobs, 8)), "--file-timeout", str(args.file_timeout), "--files", *files],
                          work=work, staging=staging, sandbox=sandbox, log=log, timeout=3600,
                          extra_installs=extra_installs)
            if out_json.is_file():
                rechecks[label] = json.loads(out_json.read_text(encoding="utf-8-sig"))
    split = confirm(cmp_, rechecks["merged"], rechecks["base"])
    verdict = verdict_for(split["confirmed"], cmp_)
    by_file: dict[str, int] = {}
    for rec in split["confirmed"]:
        by_file[rec.get("file", "?")] = by_file.get(rec.get("file", "?"), 0) + 1
    top = dict(sorted(by_file.items(), key=lambda kv: -kv[1])[:20])
    return finish(verdict, summary=summary, confirmed_by_file=top, **{k: v[:200] for k, v in split.items()})


if __name__ == "__main__":
    raise SystemExit(main())
