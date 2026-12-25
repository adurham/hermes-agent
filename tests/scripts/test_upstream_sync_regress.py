"""Tests for the upstream-sync full-suite regression check (regress_suite / regress_check / driver hook)."""

from __future__ import annotations

import json
import shutil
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
    state.mkdir(parents=True, exist_ok=True)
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


# -- phase 2: the gate graduates, then shortens the soak and holds a land on a regression ----------

def _report(verdict: str, *, passed: int = 100, tests: int = 100, confirmed: list | None = None) -> dict:
    side = {"passed": passed, "tests": tests}
    return {"verdict": verdict, "finished": "2026-12-20T00:00:00Z", "confirmed": confirmed or [], "flaky": [],
            "summary": {"base": side, "merged": side}}


def _gate_sync(tmp_path: Path, *extra: str) -> drv.Sync:
    return _sync(tmp_path, "--mode", "land", *extra)


def test_gate_graduates_after_two_clean_newest_releases_and_not_before(tmp_path: Path,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    sync = _gate_sync(tmp_path)
    assert not sync._gate_enforced()
    sync._regress_graduate("v1.0.7", _report("clean"))
    assert not sync._gate_enforced()  # one release is not enough evidence
    sync._regress_graduate("v1.0.8", _report("clean"))
    assert sync._gate_enforced() and sync.state["regress_gate"]["basis"] == ["v1.0.8", "v1.0.7"]
    assert "gate graduated" in capsys.readouterr().out


def test_gate_does_not_graduate_on_a_regression_thin_coverage_or_report_only_mode(tmp_path: Path) -> None:
    sync = _gate_sync(tmp_path)
    sync._regress_graduate("v1.0.7", _report("clean"))
    sync._regress_graduate("v1.0.8", _report("regression"))
    assert not sync._gate_enforced()
    thin = _gate_sync(tmp_path / "thin")
    thin._regress_graduate("v1.0.7", _report("clean"))
    thin._regress_graduate("v1.0.8", _report("clean", passed=60))  # the sandbox hides too much of the suite
    assert not thin._gate_enforced() and thin.state["regress_gate"]["tags"]["v1.0.8"] == "low-coverage"
    errors = _gate_sync(tmp_path / "err")
    errors._regress_graduate("v1.0.7", _report("clean"))
    errors._regress_graduate("v1.0.8", _report("error"))  # says nothing about the release
    errors._regress_graduate("v1.0.9", _report("clean"))
    assert errors._gate_enforced()
    report_only = _gate_sync(tmp_path / "ro", "--regress", "report")
    report_only._regress_graduate("v1.0.7", _report("clean"))
    report_only._regress_graduate("v1.0.8", _report("clean"))
    assert not report_only._gate_enforced()


def _write_report(sync: drv.Sync, rid: str, data: dict) -> None:
    work = sync.state_dir / "regress" / rid
    work.mkdir(parents=True, exist_ok=True)
    (work / "report.json").write_text(json.dumps(data))


def test_land_gate_waits_for_a_report_then_follows_its_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _gate_sync(tmp_path, "--regress", "enforce")
    calls: list[list[str]] = []

    def fake_run(cmd, **_kw):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=3 if cmd[:2] == ["systemctl", "--user"] else 0, stdout="", stderr="")

    monkeypatch.setattr(drv.subprocess, "run", fake_run)
    monkeypatch.setattr(drv.shutil, "which", lambda name: f"/usr/bin/{name}")
    sha, base = "a" * 40, "b" * 40
    record: dict = {}
    assert sync._regress_land_gate("v1.0.7", record, sha, base) is True  # nothing reported: start it and wait
    assert record["status"] == "regress-wait" and any(c[0].endswith("systemd-run") for c in calls)
    rid = sync._regress_id("v1.0.7", sha, base)
    _write_report(sync, rid, _report("clean"))
    assert sync._regress_land_gate("v1.0.7", record, sha, base) is False
    _write_report(sync, rid, _report("regression", confirmed=[{"id": "tests.x::t"}]))
    assert sync._regress_land_gate("v1.0.7", record, sha, base) is True and record["status"] == "regression-hold"
    ack = sync._ack_path("v1.0.7", sha)
    ack.parent.mkdir(parents=True)
    ack.write_text("")
    assert sync._regress_land_gate("v1.0.7", record, sha, base) is False  # owner override


def test_land_gate_is_inert_in_report_mode_and_a_new_base_needs_its_own_report(tmp_path: Path,
                                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    assert _gate_sync(tmp_path, "--regress", "report")._regress_land_gate("v1.0.7", {}, "a" * 40, "b" * 40) is False
    sync = _gate_sync(tmp_path / "e", "--regress", "enforce")
    monkeypatch.setattr(drv.subprocess, "run", lambda cmd, **_kw: SimpleNamespace(returncode=3, stdout="", stderr=""))
    monkeypatch.setattr(drv.shutil, "which", lambda name: None)  # cannot start: still holds
    _write_report(sync, sync._regress_id("v1.0.7", "a" * 40, "b" * 40), _report("clean"))
    assert sync._regress_land_gate("v1.0.7", {}, "a" * 40, "b" * 40) is False
    assert sync._regress_land_gate("v1.0.7", {}, "a" * 40, "c" * 40) is True  # fork main moved: no report yet


def test_error_reports_are_retried_then_need_an_ack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _gate_sync(tmp_path, "--regress", "enforce")
    monkeypatch.setattr(drv.subprocess, "run", lambda cmd, **_kw: SimpleNamespace(returncode=3, stdout="", stderr=""))
    monkeypatch.setattr(drv.shutil, "which", lambda name: None)
    sha, base = "a" * 40, "b" * 40
    rid = sync._regress_id("v1.0.7", sha, base)
    record: dict = {}
    old = dict(_report("error"), error="boom", finished="2026-12-01T00:00:00Z")
    for attempt in range(1, 3):
        _write_report(sync, rid, old)
        assert sync._regress_land_gate("v1.0.7", record, sha, base) is True
        assert record["regress"]["attempts"] == attempt and record["status"] == "regress-wait"
    _write_report(sync, rid, dict(old, finished=drv.now()))  # fresh error after two reruns: owner needed
    record["regress"]["attempts"] = 2
    assert sync._regress_land_gate("v1.0.7", record, sha, base) is True and record["status"] == "regression-hold"


def _soak_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *extra: str) -> drv.Sync:
    sync = _gate_sync(tmp_path, *extra)
    sync.state["tags"]["v1.0.6"] = {"tag": "v1.0.6", "status": "landed"}
    monkeypatch.setattr(drv, "git", lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=""))
    monkeypatch.setattr(sync, "_preview_during_soak", lambda *a, **k: None)
    return sync


def _first_seen_hours_ago(hours: float) -> str:
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))


def test_soak_is_short_only_once_the_gate_is_enforcing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sha, base = "a" * 40, "b" * 40
    legacy = _soak_sync(tmp_path / "l", monkeypatch)
    assert legacy._pre_merge_wait("v1.0.7", {"first_seen": _first_seen_hours_ago(30)}, sha, base) == 0  # 72h soak
    gated = _soak_sync(tmp_path / "g", monkeypatch, "--regress", "enforce")
    assert gated._pre_merge_wait("v1.0.7", {"first_seen": _first_seen_hours_ago(30)}, sha, base) is None  # 24h soak
    assert gated._pre_merge_wait("v1.0.7", {"first_seen": _first_seen_hours_ago(10)}, sha, base) == 0
    minor = gated._pre_merge_wait("v1.1.0", {"first_seen": _first_seen_hours_ago(30)}, sha, base)
    assert minor == 0  # a minor release still needs 48h
    assert gated._pre_merge_wait("v1.1.0", {"first_seen": _first_seen_hours_ago(50)}, sha, base) is None


def test_major_release_needs_an_ack_and_the_previous_land_must_be_promoted(tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    sha, base = "a" * 40, "b" * 40
    sync = _soak_sync(tmp_path, monkeypatch, "--regress", "enforce")
    record = {"first_seen": _first_seen_hours_ago(24 * 8)}
    assert sync._pre_merge_wait("v2.0.0", record, sha, base) == 0 and record["status"] == "held"
    ack = sync._ack_path("v2.0.0", sha)
    ack.parent.mkdir(parents=True)
    ack.write_text("")
    assert sync._pre_merge_wait("v2.0.0", {"first_seen": _first_seen_hours_ago(24 * 8)}, sha, base) is None
    sync.state["last_land"] = {"tag": "v1.0.6", "sha": "c" * 40, "at": _first_seen_hours_ago(30)}
    assert sync._pre_merge_wait("v1.0.7", {"first_seen": _first_seen_hours_ago(30)}, sha, base) == 0  # unpromoted
    sync.state["promoted"] = {"sha": "c" * 40}
    assert sync._pre_merge_wait("v1.0.7", {"first_seen": _first_seen_hours_ago(30)}, sha, base) is None


# -- triage: what the merge itself explains is reported but never blocks -----------------------------

def test_triage_separates_release_churn_and_preserved_ci_from_real_suspects() -> None:
    suspects = [
        {"id": "t.a::gone", "file": "tests/a.py", "base": "passed", "merged": "missing"},
        {"id": "t.b::gone", "file": "tests/b.py", "base": "passed", "merged": "missing"},
        {"id": "t.a::fails", "file": "tests/a.py", "base": "passed", "merged": "failed"},
        {"id": "t.ci::fails", "file": "tests/ci/test_gate.py", "base": "passed", "merged": "failed"},
        {"id": "t.a::skip", "file": "tests/a.py", "base": "passed", "merged": "skipped"},
    ]
    out = rs.triage(suspects, frozenset({"tests/a.py"}))
    assert [r["id"] for r in out["upstream_changed"]] == ["t.a::gone", "t.a::skip"]
    assert [r["id"] for r in out["ci_preserved"]] == ["t.ci::fails"]
    # a failing test is never excused by its file having changed; a missing test in an untouched file is a real loss
    assert [r["id"] for r in out["suspects"]] == ["t.b::gone", "t.a::fails"]


def test_test_ids_embedding_the_tree_path_compare_equal_across_trees(tmp_path: Path) -> None:
    repo = tmp_path / "tree-one"
    (repo / "tests").mkdir(parents=True)
    (repo / "conftest.py").write_text("")
    (repo / "tests" / "test_p.py").write_text(
        "import pytest\nfrom pathlib import Path\n\n@pytest.mark.parametrize('p', [str(Path(__file__).parent)])\n"
        "def test_p(p):\n    pass\n")
    other = tmp_path / "tree-two"
    shutil.copytree(repo, other)
    ids = []
    for tree in (repo, other):
        (tmp_path / "scratch").mkdir(exist_ok=True)
        by_file, status = rs.run_group(tree, sys.executable, ["tests/test_p.py"], tmp_path / "scratch", 120)
        assert status == "ok"
        ids.append(sorted(by_file["tests/test_p.py"]))
    assert ids[0] == ids[1] and "<repo>" in ids[0][0]


# -- review follow-ups: collection errors, relative floor, blocking vs shortened soak, ack demotion ----------

def _full(results: dict[str, str], origin: dict[str, str]) -> dict:
    return {"summary": {"passed": sum(v == "passed" for v in results.values()), "tests": len(results), "incomplete": False},
            "results": results, "origin": origin, "not_run": []}


def test_a_module_that_stops_importing_is_a_regression_the_triage_cannot_excuse() -> None:
    base = _full({"tests.m::test_a": "passed", "tests.m::test_b": "passed"},
                 {"tests.m::test_a": "tests/m.py", "tests.m::test_b": "tests/m.py"})
    merged = _full({"::tests.m": "error"}, {"::tests.m": "tests/m.py"})
    out = rs.compare(base, merged)
    assert out["collection_errors"] == ["::tests.m"] and out["verdict"] == "regression"
    errors = [r for r in out["regressions"] if r["merged"] == "collection-error"]
    broken = frozenset(e["file"] for e in errors)
    triaged = rs.triage(out["regressions"], frozenset({"tests/m.py"}), broken)  # the file "changed" in the merge
    assert triaged["upstream_changed"] == [] and len(triaged["suspects"]) == 3
    # an import error the base already had is not the merge's
    assert rs.compare(merged, merged)["collection_errors"] == []


def test_confirm_handles_collection_errors_by_rerunning_the_import() -> None:
    reg = {"id": "::tests.m", "file": "tests/m.py", "base": "collected", "merged": "collection-error"}
    cmp_ = {"regressions": [reg], "newly_skipped": []}
    still_broken = rc.confirm(cmp_, {"tests/m.py": [{"::tests.m": "error"}, {"::tests.m": "error"}]}, {"tests/m.py": [{}]})
    assert [r["id"] for r in still_broken["confirmed"]] == ["::tests.m"]
    fixed = rc.confirm(cmp_, {"tests/m.py": [{}, {}]}, {"tests/m.py": [{}]})
    assert [r["id"] for r in fixed["flaky"]] == ["::tests.m"]
    base_had_it = rc.confirm(cmp_, {"tests/m.py": [{"::tests.m": "error"}]}, {"tests/m.py": [{"::tests.m": "error"}]})
    assert [r["id"] for r in base_had_it["base_unstable"]] == ["::tests.m"]


def test_clean_needs_the_merged_run_to_cover_what_the_base_run_did(tmp_path: Path) -> None:
    sync = _gate_sync(tmp_path)
    data = _report("clean")
    data["summary"] = {"base": {"passed": 970, "tests": 1000}, "merged": {"passed": 940, "tests": 1000}}
    assert not sync._regress_coverage_ok(data)  # 3 points below the base
    data["summary"]["merged"]["passed"] = 965
    assert sync._regress_coverage_ok(data)
    data["summary"]["base"]["passed"] = 600
    data["summary"]["merged"]["passed"] = 600
    assert not sync._regress_coverage_ok(data)  # the sandbox hides most of the suite from both sides


def test_a_regression_blocks_in_auto_mode_before_the_soak_is_shortened(tmp_path: Path) -> None:
    sync = _gate_sync(tmp_path)  # default: auto, not graduated
    assert sync._gate_blocking() and not sync._gate_enforced()
    assert not _gate_sync(tmp_path / "r", "--regress", "report")._gate_blocking()
    sha, base = "a" * 40, "b" * 40
    _write_report(sync, sync._regress_id("v1.0.7", sha, base), _report("regression", confirmed=[{"id": "tests.x::t"}]))
    record: dict = {}
    assert sync._regress_land_gate("v1.0.7", record, sha, base) is True and record["status"] == "regression-hold"


def test_using_an_ack_demotes_the_gate_and_resets_the_clean_count(tmp_path: Path) -> None:
    sync = _gate_sync(tmp_path)
    sync._regress_graduate("v1.0.7", _report("clean"))
    sync._regress_graduate("v1.0.8", _report("clean"))
    assert sync._gate_enforced()
    ack = sync._ack_path("v1.0.9", "a" * 40)
    ack.parent.mkdir(parents=True)
    ack.write_text("")
    assert sync._regress_land_gate("v1.0.9", {}, "a" * 40, "b" * 40) is False
    assert not sync._gate_enforced() and sync.state["regress_gate"]["tags"] == {}


def test_provision_error_is_retried_silently_and_alerted_only_after_a_day(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _gate_sync(tmp_path, "--regress", "enforce")
    monkeypatch.setattr(drv.subprocess, "run", lambda cmd, **_kw: SimpleNamespace(returncode=3, stdout="", stderr=""))
    monkeypatch.setattr(drv.shutil, "which", lambda name: None)
    sha, base = "a" * 40, "b" * 40
    rid = sync._regress_id("v1.0.7", sha, base)
    record: dict = {}
    fresh = dict(_report("provision_error"), error="setup-hermes failed", finished=drv.now(),
                 dependency_inputs_changed=True)
    _write_report(sync, rid, fresh)
    assert sync._regress_land_gate("v1.0.7", record, sha, base) is True
    assert record["status"] == "regress-wait"  # retried, not held
    assert "keeps failing" not in capsys.readouterr().out  # no alert on the first failure
    assert record["regress"]["provision_failed_at"]
    # The same failure still present a day later alerts.
    record["regress"]["provision_failed_at"] = "2026-12-01T00:00:00Z"
    sync._regress_land_gate("v1.0.7", record, sha, base)
    assert "keeps failing" in capsys.readouterr().out
    # After the retry budget the land is held as a provisioning failure.
    record["regress"]["attempts"] = 2
    assert sync._regress_land_gate("v1.0.7", record, sha, base) is True
    assert record["status"] == "provision-hold"


def test_gate_env_uses_the_provisioned_merged_env_without_activation(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / ".hermes" / "tools").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    sync = _sync(tmp_path)
    py = tmp_path / "merged-venv-bin-python"
    py.write_text("#!/bin/sh\n", encoding="utf-8")
    env, tmp = sync.gate_env("b" * 40, "v1.0.8", str(py))
    try:
        assert env["UPSTREAM_SYNC_TEST_PYTHON"] == str(py)
        assert env["HERMES_PYTHON"] == str(py)
        assert env["__HERMES_TEST_PYTHON"] == str(py)
        assert "__HERMES_ACTIVATED" not in env
    finally:
        import shutil as _shutil
        _shutil.rmtree(tmp, ignore_errors=True)


def test_merged_test_python_comes_from_the_report_only_when_deps_changed(tmp_path: Path) -> None:
    sync = _sync(tmp_path)
    sha, base, tag = "a" * 40, "b" * 40, "v1.0.8"
    rid = sync._regress_id(tag, sha, base)
    fake_py = tmp_path / "py"
    fake_py.write_text("", encoding="utf-8")
    _write_report(sync, rid, {"dependency_inputs_changed": True, "merged_test_python": str(fake_py)})
    assert sync._merged_test_python(tag, sha, base) == str(fake_py)
    _write_report(sync, rid, {"dependency_inputs_changed": False, "merged_test_python": str(fake_py)})
    assert sync._merged_test_python(tag, sha, base) == ""


def test_agent_conflicts_never_include_lockfiles() -> None:
    assert drv.Sync._agent_conflicts(["pnpm-lock.yaml", "uv.lock", "FORK.md", "apps/a.ts"]) == ["apps/a.ts"]
    assert drv.Sync._agent_conflicts(["pnpm-lock.yaml", "uv.lock"]) == []


def test_a_packaged_resolution_may_include_a_lockfile_and_it_is_ignored(tmp_path: Path) -> None:
    sync = _sync(tmp_path)
    sha, base, tag = "a" * 40, "b" * 40, "v1.0.8"
    conflicts = ["pnpm-lock.yaml", "apps/a.ts"]
    rdir = sync.state_dir / "resolutions" / sync._resolution_id(tag, sha, base)
    (rdir / "files" / "apps").mkdir(parents=True)
    (rdir / "files" / "apps" / "a.ts").write_text("resolved\n", encoding="utf-8")
    (rdir / "files" / "pnpm-lock.yaml").write_text("lock hand edit\n", encoding="utf-8")
    import hashlib
    meta = {"tag": tag, "sha": sha, "base": base, "files": {
        "apps/a.ts": {"action": "write", "sha256": hashlib.sha256(b"resolved\n").hexdigest()},
        "pnpm-lock.yaml": {"action": "write", "sha256": hashlib.sha256(b"lock hand edit\n").hexdigest()},
    }}
    (rdir / "resolution.json").write_text(json.dumps(meta), encoding="utf-8")
    loaded = sync._load_resolution(tag, sha, base, conflicts)
    assert loaded is not None and set(loaded) == {"apps/a.ts"}
    assert "lock hand edit" not in str(loaded)


# -- dependency provisioning in the regression worker -------------------------------------------

def _staging_with_deps(tmp_path: Path) -> tuple[Path, str, str]:
    repo = _tiny_repo(tmp_path / "staging")
    (repo / "pyproject.toml").write_text("[project]\nname = \"tiny\"\nversion = \"1.0\"\n", encoding="utf-8")
    _git(repo, "init", "-q", "--initial-branch", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "upstream", base)
    (repo / "pyproject.toml").write_text("[project]\nname = \"tiny\"\nversion = \"1.1\"\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "upstream release")
    _git(repo, "tag", "v9.9.1")
    tag_sha = _git(repo, "rev-parse", "v9.9.1^{commit}")
    _git(repo, "checkout", "-q", "main")
    (repo / "fork.txt").write_text("fork\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fork change")
    return repo, base, tag_sha


def test_worker_provisions_a_merged_env_when_python_dep_inputs_change(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging, base, tag_sha = _staging_with_deps(tmp_path)
    calls: list[Path] = []

    def fake_provision(checkout: Path, **_kw):
        calls.append(Path(checkout))
        return {"ok": True, "test_python": sys.executable, "install_dir": "/nonexistent", "key": "k"}

    monkeypatch.setattr(rc.provision, "provision_testenv", fake_provision)
    monkeypatch.setattr(rc.provision, "gc_installs", lambda *a, **k: [])
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    assert rc.main(["--staging", str(staging), "--state-dir", str(state), "--tag", "v9.9.1", "--tag-sha", tag_sha,
                    "--base", base, "--python", sys.executable, "--sandbox", "off", "--jobs", "2", "--batch", "3",
                    "--file-timeout", "120"]) == 0
    report = json.loads((state / "regress" / rc.report_id(state, "v9.9.1", tag_sha, base) / "report.json").read_text())
    assert report["verdict"] == "clean", report
    assert report["dependency_inputs_changed"] is True
    assert report["merged_test_python"] == sys.executable and calls and calls[0].name == "merged"


def test_worker_reports_provision_error_when_lockfile_sources_fail(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging, base, tag_sha = _staging_with_deps(tmp_path)
    monkeypatch.setattr(rc.lockfile_check, "check", lambda *a, **k: ["uv.lock: new non-registry source git=\"x\""])
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    assert rc.main(["--staging", str(staging), "--state-dir", str(state), "--tag", "v9.9.1", "--tag-sha", tag_sha,
                    "--base", base, "--python", sys.executable, "--sandbox", "off", "--jobs", "2", "--batch", "3",
                    "--file-timeout", "120"]) == 0
    report = json.loads((state / "regress" / rc.report_id(state, "v9.9.1", tag_sha, base) / "report.json").read_text())
    assert report["verdict"] == "provision_error" and "lockfile sources" in report["error"]


def test_worker_reports_provision_error_when_setup_hermes_fails(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    staging, base, tag_sha = _staging_with_deps(tmp_path)
    monkeypatch.setattr(rc.provision, "provision_testenv",
                        lambda *a, **k: {"ok": False, "error": "setup-hermes.sh exited 1: boom"})
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    assert rc.main(["--staging", str(staging), "--state-dir", str(state), "--tag", "v9.9.1", "--tag-sha", tag_sha,
                    "--base", base, "--python", sys.executable, "--sandbox", "off", "--jobs", "2", "--batch", "3",
                    "--file-timeout", "120"]) == 0
    report = json.loads((state / "regress" / rc.report_id(state, "v9.9.1", tag_sha, base) / "report.json").read_text())
    assert report["verdict"] == "provision_error" and "dependency provisioning" in report["error"]


def test_a_cleanly_merged_but_broken_lockfile_is_reseeded_from_the_tag(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Git merges two lockfiles line by line without a conflict, and the generator cannot read the result."""
    repo = _tiny_repo(tmp_path / "repo")
    (repo / "pnpm-lock.yaml").write_text("release\n", encoding="utf-8")
    _git(repo, "init", "-q", "--initial-branch", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "release")
    _git(repo, "tag", "v9.9.0")
    (repo / "pnpm-lock.yaml").write_text("dangling\n", encoding="utf-8")
    generated_from: list[str] = []

    def fake_check(checkout: Path, name: str, **_kw):
        return (checkout / name).read_text(encoding="utf-8") == "release\n", "stale"

    def fake_regenerate(checkout: Path, name: str, **_kw):
        generated_from.append((checkout / name).read_text(encoding="utf-8"))
        return generated_from[-1] == "release\n", "ERR_PNPM_LOCKFILE_MISSING_DEPENDENCY"

    monkeypatch.setattr(drv.provision, "check_lockfile", fake_check)
    monkeypatch.setattr(drv.provision, "regenerate_lockfile", fake_regenerate)
    ok, detail = drv.provision.reconcile_lockfile(repo, "pnpm-lock.yaml", "v9.9.0", conflicted=False)
    assert ok, detail
    assert generated_from == ["dangling\n", "release\n"]


def test_a_conflicted_lockfile_is_regenerated_not_hand_resolved(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _tiny_repo(tmp_path / "repo")
    lock = "lockfileVersion: '9.0'\nimporters:\n  .:\n    dependencies:\n      a:\n        specifier: 1.0.0\n"
    (repo / "pnpm-lock.yaml").write_text(lock, encoding="utf-8")
    _git(repo, "init", "-q", "--initial-branch", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "-b", "upstream")
    (repo / "pnpm-lock.yaml").write_text(lock.replace("1.0.0", "1.5.0"), encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "upstream release")
    _git(repo, "tag", "v9.9.0")
    tag_sha = _git(repo, "rev-parse", "v9.9.0^{commit}")
    _git(repo, "checkout", "-q", "main")
    (repo / "pnpm-lock.yaml").write_text(lock.replace("1.0.0", "2.0.0"), encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "fork pin")
    base = _git(repo, "rev-parse", "HEAD")
    state = tmp_path / "state"
    state.mkdir()
    sync = drv.Sync(drv.parse_args(["--repo", str(repo), "--state-dir", str(state), "--mode", "report"]))
    sync.load_state()
    calls: list[tuple[str, bool]] = []

    def fake_reconcile(worktree: Path, name: str, tag: str, *, conflicted: bool, **_kw):
        calls.append((name, conflicted))
        (Path(worktree) / name).write_text(lock + "# regenerated\n", encoding="utf-8")
        return True, f"{name} regenerated"

    monkeypatch.setattr(drv.provision, "reconcile_lockfile", fake_reconcile)
    assert sync._merge_and_commit("v9.9.0", None, base, tag_sha, sign=False) is None
    assert ("pnpm-lock.yaml", True) in calls
    committed = subprocess.run(["git", "-C", str(repo), "show", "HEAD:pnpm-lock.yaml"],
                               capture_output=True, text=True, check=True).stdout
    assert committed == lock + "# regenerated\n"
