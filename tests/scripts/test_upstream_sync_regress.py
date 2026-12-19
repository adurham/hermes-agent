"""Tests for the upstream-sync full-suite regression check (regress_suite / regress_check / driver hook)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SYNC_DIR = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync"
sys.path.insert(0, str(SYNC_DIR))

import regress_check as rc
import regress_suite as rs
import sync_upstream_release as drv


def _payload(results: dict[str, str], origin: dict[str, str] | None = None, *, not_run: list[str] | None = None) -> dict:
    return {
        "summary": {"passed": sum(v == "passed" for v in results.values()), "tests": len(results),
                    "incomplete": bool(not_run)},
        "results": results,
        "origin": origin or {tid: tid.split("::")[0].replace(".", "/") + ".py" for tid in results},
        "not_run": not_run or [],
    }


# -- pure comparison ---------------------------------------------------------------------------

def test_compare_flags_only_previously_passing_tests_that_stopped_passing() -> None:
    base = _payload({"tests.a::ok": "passed", "tests.a::was_red": "failed", "tests.a::breaks": "passed",
                     "tests.a::gone": "passed", "tests.a::dropped": "passed", "tests.b::kept": "passed"})
    merged = _payload({"tests.a::ok": "passed", "tests.a::was_red": "passed", "tests.a::breaks": "failed",
                       "tests.a::dropped": "skipped", "tests.b::kept": "passed", "tests.a::new": "failed"})
    out = rs.compare(base, merged)
    assert [r["id"] for r in out["regressions"]] == ["tests.a::breaks", "tests.a::gone"]
    assert {r["id"]: r["merged"] for r in out["regressions"]} == {"tests.a::breaks": "failed", "tests.a::gone": "missing"}
    assert [r["id"] for r in out["newly_skipped"]] == ["tests.a::dropped"]
    assert out["fixed"] == 1
    assert out["verdict"] == "regression"


def test_compare_ignores_failures_present_on_both_sides_and_new_failing_tests() -> None:
    base = _payload({"tests.a::red": "failed", "tests.a::ok": "passed"})
    merged = _payload({"tests.a::red": "failed", "tests.a::ok": "passed", "tests.a::brand_new": "failed"})
    assert rs.compare(base, merged)["verdict"] == "clean"


def test_compare_treats_tests_of_a_deleted_file_as_removed_not_regressed() -> None:
    base = _payload({"tests.old::t": "passed"}, {"tests.old::t": "tests/old.py"})
    merged = _payload({})
    out = rs.compare(base, merged, removed_files=frozenset({"tests/old.py"}))
    assert out["regressions"] == [] and out["removed"] == ["tests.old::t"] and out["verdict"] == "clean"


def test_compare_reports_unknown_for_files_that_never_ran_and_marks_the_run_incomplete() -> None:
    base = _payload({"tests.slow::t": "passed"}, {"tests.slow::t": "tests/slow.py"})
    merged = _payload({}, not_run=["tests/slow.py"])
    out = rs.compare(base, merged)
    assert out["regressions"] == [] and out["unknown"] == ["tests.slow::t"] and out["verdict"] == "incomplete"


# -- junit parsing and the suite runner ---------------------------------------------------------

def test_parse_junit_maps_each_outcome(tmp_path: Path) -> None:
    xml = tmp_path / "r.xml"
    xml.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="tests.a" name="p" file="tests/a.py"/>'
        '<testcase classname="tests.a" name="f" file="tests/a.py"><failure message="x"/></testcase>'
        '<testcase classname="tests.a" name="e" file="tests/a.py"><error message="x"/></testcase>'
        '<testcase classname="tests.a" name="s" file="tests/a.py"><skipped type="pytest.skip" message="why"/></testcase>'
        '<testcase classname="tests.a" name="x" file="tests/a.py"><skipped type="pytest.xfail" message="xfail"/></testcase>'
        '</testsuite></testsuites>'
    )
    assert {tid: out for _f, tid, out in rs.parse_junit(xml)} == {
        "tests.a::p": "passed", "tests.a::f": "failed", "tests.a::e": "error",
        "tests.a::s": "skipped", "tests.a::x": "xfailed",
    }
    assert rs.parse_junit(tmp_path / "missing.xml") == []


def _tiny_repo(path: Path, *, value: int = 1) -> Path:
    (path / "tests").mkdir(parents=True, exist_ok=True)
    (path / "conftest.py").write_text("")
    (path / "lib.py").write_text(f"VALUE = {value}\n")
    (path / "tests" / "test_lib.py").write_text("from lib import VALUE\n\ndef test_value():\n    assert VALUE == 1\n")
    (path / "tests" / "test_other.py").write_text("def test_other():\n    pass\n\ndef test_other_two():\n    pass\n")
    return path


def test_run_suite_records_one_outcome_per_test_and_resumes(tmp_path: Path) -> None:
    repo = _tiny_repo(tmp_path / "repo", value=2)
    (repo / "tests" / "test_broken_import.py").write_text("import not_a_real_module_xyz\n\ndef test_never():\n    pass\n")
    out = tmp_path / "out"
    summary = rs.run_suite(repo, sys.executable, out, jobs=2, file_timeout=120, budget=300, batch=3)
    data = json.loads((out / "results.json").read_text())
    outcomes = {tid.split("::")[1]: v for tid, v in data["results"].items()}
    assert outcomes["test_value"] == "failed"
    assert outcomes["test_other"] == outcomes["test_other_two"] == "passed"
    assert any(v in ("error", "crash") for tid, v in data["results"].items() if "broken_import" in data["origin"][tid])
    assert summary["files"] == 3 and not summary["incomplete"]
    # A second call resumes from progress.jsonl without rerunning anything.
    (repo / "tests" / "test_lib.py").write_text("def test_value():\n    assert False\n")
    again = rs.run_suite(repo, sys.executable, out, jobs=2, file_timeout=120, budget=300, batch=3)
    assert again["passed"] == summary["passed"]


def test_run_suite_stops_launching_after_the_budget_and_says_so(tmp_path: Path) -> None:
    repo = _tiny_repo(tmp_path / "repo")
    summary = rs.run_suite(repo, sys.executable, tmp_path / "out", jobs=1, file_timeout=60, budget=-1, batch=1)
    assert summary["incomplete"] and summary["files_not_run"] == 2


# -- rechecks decide what counts -----------------------------------------------------------------

def test_confirm_separates_real_regressions_from_flakes_and_unstable_baselines() -> None:
    cmp_ = {"regressions": [
        {"id": "t::real", "file": "tests/a.py", "base": "passed", "merged": "failed"},
        {"id": "t::flaky", "file": "tests/a.py", "base": "passed", "merged": "failed"},
        {"id": "t::unstable", "file": "tests/b.py", "base": "passed", "merged": "failed"},
    ], "newly_skipped": []}
    merged = {"tests/a.py": [{"t::real": "failed", "t::flaky": "failed"}, {"t::real": "failed", "t::flaky": "passed"}],
              "tests/b.py": [{"t::unstable": "failed"}, {"t::unstable": "failed"}]}
    base = {"tests/a.py": [{"t::real": "passed", "t::flaky": "passed"}], "tests/b.py": [{"t::unstable": "failed"}]}
    out = rc.confirm(cmp_, merged, base)
    assert [r["id"] for r in out["confirmed"]] == ["t::real"]
    assert [r["id"] for r in out["flaky"]] == ["t::flaky"]
    assert [r["id"] for r in out["base_unstable"]] == ["t::unstable"]
    assert rc.verdict_for(out["confirmed"], {"base": {}, "merged": {}}) == "regression"
    assert rc.verdict_for([], {"base": {}, "merged": {"incomplete": True}}) == "incomplete"
    assert rc.verdict_for([], {"base": {}, "merged": {}}) == "clean"


# -- the whole worker on a tiny upstream/fork ---------------------------------------------------

def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), "-c", "commit.gpgsign=false", "-c", "user.name=T",
                           "-c", "user.email=t@example.invalid", *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def _staging(tmp_path: Path, *, upstream_value: int) -> tuple[Path, str, str]:
    repo = _tiny_repo(tmp_path / "staging")
    _git(repo, "init", "-q", "--initial-branch", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base_root = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "upstream", base_root)
    (repo / "lib.py").write_text(f"VALUE = {upstream_value}\n# release\n")
    _git(repo, "commit", "-q", "-am", "upstream release")
    _git(repo, "tag", "v9.9.0")
    tag_sha = _git(repo, "rev-parse", "v9.9.0^{commit}")
    _git(repo, "checkout", "-q", "main")
    (repo / "fork.txt").write_text("fork\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fork change")
    return repo, _git(repo, "rev-parse", "HEAD"), tag_sha


def _worker(tmp_path: Path, staging: Path, base: str, tag_sha: str) -> dict:
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    assert rc.main(["--staging", str(staging), "--state-dir", str(state), "--tag", "v9.9.0", "--tag-sha", tag_sha,
                    "--base", base, "--python", sys.executable, "--sandbox", "off", "--jobs", "2", "--batch", "3",
                    "--file-timeout", "120"]) == 0
    rid = rc.report_id(state, "v9.9.0", tag_sha, base)
    return json.loads((state / "regress" / rid / "report.json").read_text())


def test_worker_reports_a_regression_introduced_by_the_merge(tmp_path: Path) -> None:
    staging, base, tag_sha = _staging(tmp_path, upstream_value=2)
    report = _worker(tmp_path, staging, base, tag_sha)
    assert report["verdict"] == "regression", report
    assert [r["id"].split("::")[1] for r in report["confirmed"]] == ["test_value"]
    assert report["baseline"] == "fresh"
    again = _worker(tmp_path, staging, base, tag_sha)  # same base: the baseline is reused
    assert again["baseline"] == "cached" and again["verdict"] == "regression"
    assert not (tmp_path / "state" / "regress" / report["id"] / "merged").exists()


def test_worker_reports_clean_when_nothing_that_passed_stops_passing(tmp_path: Path) -> None:
    staging, base, tag_sha = _staging(tmp_path, upstream_value=1)
    report = _worker(tmp_path, staging, base, tag_sha)
    assert report["verdict"] == "clean", report
    assert report["confirmed"] == [] and report["summary"]["merged"]["passed"] >= 2


# -- driver hook: report-only, detached, never blocking --------------------------------------------

def _sync(tmp_path: Path, *extra: str) -> drv.Sync:
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    sync = drv.Sync(drv.parse_args(["--repo", str(tmp_path / "staging"), "--state-dir", str(state), *extra]))
    sync.load_state()
    return sync


def test_report_id_matches_between_driver_and_worker(tmp_path: Path) -> None:
    sync = _sync(tmp_path)
    rdir = sync.state_dir / "resolutions" / sync._resolution_id("v1.0.7", "a" * 40, "b" * 40)
    assert sync._regress_id("v1.0.7", "a" * 40, "b" * 40) == rc.report_id(sync.state_dir, "v1.0.7", "a" * 40, "b" * 40)
    rdir.mkdir(parents=True)
    (rdir / "resolution.json").write_text("{}")
    assert sync._regress_id("v1.0.7", "a" * 40, "b" * 40) == rc.report_id(sync.state_dir, "v1.0.7", "a" * 40, "b" * 40)
    assert not sync._regress_id("v1.0.7", "a" * 40, "b" * 40).endswith("__none")


def test_driver_starts_the_check_once_as_a_detached_unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=3 if cmd[:2] == ["systemctl", "--user"] else 0, stdout="", stderr="")

    monkeypatch.setattr(drv.subprocess, "run", fake_run)
    monkeypatch.setattr(drv.shutil, "which", lambda name: f"/usr/bin/{name}")
    record: dict = {}
    sync._regress_report_only("v1.0.7", record, "a" * 40, "b" * 40)
    started = [c for c in calls if c[0].endswith("systemd-run")]
    assert len(started) == 1
    assert "--user" in started[0] and "OOMPolicy=continue" in started[0] and "--collect" in started[0]
    assert "regress_check.py" in " ".join(started[0]) and record["regress"]["verdict"] == "running"
    sync._regress_report_only("v1.0.7", record, "a" * 40, "b" * 40)  # inside the retry window: no second start
    assert len([c for c in calls if c[0].endswith("systemd-run")]) == 1


def test_driver_reports_a_finished_check_without_touching_the_land_decision(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    sync = _sync(tmp_path)
    rid = sync._regress_id("v1.0.7", "a" * 40, "b" * 40)
    work = sync.state_dir / "regress" / rid
    work.mkdir(parents=True)
    (work / "report.json").write_text(json.dumps({
        "verdict": "regression", "finished": "2026-12-20T00:00:00Z",
        "confirmed": [{"id": "tests.x::test_y"}], "flaky": []}))
    record: dict = {"status": "soaking"}
    sync._regress_report_only("v1.0.7", record, "a" * 40, "b" * 40)
    assert record["status"] == "soaking" and record["regress"]["verdict"] == "regression"
    assert "tests.x::test_y" in capsys.readouterr().out


def test_driver_check_can_be_turned_off_and_never_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    off = _sync(tmp_path, "--regress", "off")
    off._regress_report_only("v1.0.7", {}, "a" * 40, "b" * 40)  # no state touched, no processes started

    def boom(*_a, **_kw):
        raise OSError("systemctl exploded")

    monkeypatch.setattr(drv.subprocess, "run", boom)
    _sync(tmp_path)._regress_report_only("v1.0.7", {}, "a" * 40, "b" * 40)  # logged, not raised


def test_parse_junit_refuses_documents_that_declare_entities(tmp_path: Path) -> None:
    xml = tmp_path / "evil.xml"
    xml.write_text('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><testsuites><testsuite>'
                   '<testcase classname="t" name="n">&a;</testcase></testsuite></testsuites>')
    assert rs.parse_junit(xml) == []


def test_resolution_ready_is_rederived_for_each_base_so_a_stale_flag_never_starts_a_check(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path)
    monkeypatch.setattr(sync, "classify", lambda base, sha: (2, ["apps/a.ts"]))
    monkeypatch.setattr(sync, "sensitive_diff", lambda base, sha: [])
    monkeypatch.setattr(sync, "_request_resolution", lambda *a, **k: tmp_path / "pending.json")
    record: dict = {"resolution_ready": True}  # left over from the previous base
    monkeypatch.setattr(sync, "_load_resolution", lambda *a, **k: None)
    sync._preview_during_soak("v1.0.7", record, "a" * 40, "b" * 40)
    assert record["resolution_ready"] is False
    monkeypatch.setattr(sync, "_load_resolution", lambda *a, **k: {"apps/a.ts": {"action": "delete"}})
    sync._preview_during_soak("v1.0.7", record, "a" * 40, "c" * 40)
    assert record["resolution_ready"] is True
