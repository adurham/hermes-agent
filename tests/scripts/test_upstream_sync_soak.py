"""Line-age soak: upstream patches arrive faster than the soak, so a newer tag must not restart the clock."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

SYNC_DIR = Path(__file__).resolve().parents[2] / "scripts" / "fork" / "upstream_sync"
sys.path.insert(0, str(SYNC_DIR))

import sync_upstream_release as drv

SHA, BASE = "a" * 40, "b" * 40


def _ago(hours: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))


def _sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sightings: dict[str, float]) -> drv.Sync:
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    sync = drv.Sync(drv.parse_args(["--repo", str(tmp_path / "staging"), "--state-dir", str(state),
                                    "--mode", "land", "--regress", "report"]))
    sync.load_state()
    sync.state["tags"]["v1.0.6"] = {"tag": "v1.0.6", "status": "landed"}
    sync.state["releases"] = {"v1.0.5": {"first_seen": _ago(400)}, "v1.0.6": {"first_seen": _ago(300)}}
    for tag, hours in sightings.items():
        sync.state["releases"][tag] = {"first_seen": _ago(hours)}
    monkeypatch.setattr(drv, "git", lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=""))
    monkeypatch.setattr(sync, "_preview_during_soak", lambda *a, **k: None)
    return sync


def _wait(sync: drv.Sync, tag: str, own_hours: float) -> int | None:
    return sync._pre_merge_wait(tag, {"first_seen": _ago(own_hours)}, SHA, BASE)


def test_a_newer_patch_inherits_the_age_of_the_line_instead_of_restarting_it(tmp_path: Path,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path, monkeypatch, {"v1.0.7": 80, "v1.0.8": 30})
    assert _wait(sync, "v1.0.8", 30) is None  # 80h line age >= 72h, own 30h >= 24h
    young = _sync(tmp_path / "y", monkeypatch, {"v1.0.7": 50, "v1.0.8": 30})
    assert _wait(young, "v1.0.8", 30) == 0  # 50h line age is still inside the 72h soak


def test_the_newest_tag_must_itself_have_been_sighted_for_a_day(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path, monkeypatch, {"v1.0.7": 200, "v1.0.8": 10})
    record = {"first_seen": _ago(10)}
    assert sync._pre_merge_wait("v1.0.8", record, SHA, BASE) == 0
    assert record["status"] == "soaking" and record["soak_anchor"] == _ago(200)


def test_a_tag_nobody_superseded_keeps_the_plain_per_tag_soak(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path, monkeypatch, {"v1.0.7": 60})
    assert _wait(sync, "v1.0.7", 60) == 0
    assert _wait(_sync(tmp_path / "o", monkeypatch, {"v1.0.7": 73}), "v1.0.7", 73) is None


def test_landed_releases_and_other_lines_never_anchor_the_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path, monkeypatch, {"v1.1.0": 60, "v1.0.9": 500})
    # v1.1.0 is a minor bump: its line is 1.1, so the 500h-old v1.0.9 and the landed v1.0.6 are ignored.
    assert _wait(sync, "v1.1.0", 60) == 0
    assert sync._line_anchor((1, 1, 0), {"first_seen": _ago(60)}) == pytest.approx(time.time() - 60 * 3600, abs=5)


def test_a_moved_tag_resets_its_sighting_so_it_cannot_ride_an_old_anchor(tmp_path: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path, monkeypatch, {"v1.0.8": 200})
    sync.state["tags"]["v1.0.8"] = {"tag": "v1.0.8", "sha": "c" * 40, "status": "soaking", "first_seen": _ago(200)}
    assert sync._handle_record_sha("v1.0.8", SHA) == 0  # tag moved: clock restarts
    seen = drv._ts(sync.state["releases"]["v1.0.8"]["first_seen"])
    assert time.time() - seen < 60
    assert _wait(sync, "v1.0.8", 0) == 0


def test_the_override_flag_keeps_the_old_per_tag_behaviour(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path, monkeypatch, {"v1.0.7": 500, "v1.0.8": 1})
    sync.args.min_age_hours = 0.0
    assert _wait(sync, "v1.0.8", 1) is None  # rehearsals and tests are not subject to the line rule


def test_a_soak_that_ends_on_a_new_base_waits_for_the_resolver_instead_of_handing_off(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    sync = _sync(tmp_path, monkeypatch, {"v1.0.8": 80})
    triggered: list[str] = []
    monkeypatch.setattr(sync, "_trigger_resolver", triggered.append)
    conflicts = ["agent/estop.py"]
    record: dict = {}
    assert sync._wait_for_resolution("v1.0.8", record, SHA, BASE, conflicts, []) is True
    assert record["status"] == "resolving" and len(triggered) == 1
    pending = sync.state_dir / "pending_resolution.json"
    data = json.loads(pending.read_text(encoding="utf-8"))
    # a resolver that blocked on this base, a human-only conflict, a sensitive diff and a late wait all hand off
    data["status"], data["failed_at"] = "failed", drv.now()
    pending.write_text(json.dumps(data), encoding="utf-8")
    assert sync._wait_for_resolution("v1.0.8", {}, SHA, BASE, conflicts, []) is False
    data.update({"status": "requested", "requested_at": _ago(drv.RESOLUTION_WAIT_HOURS + 1)})
    pending.write_text(json.dumps(data), encoding="utf-8")
    assert sync._wait_for_resolution("v1.0.8", {}, SHA, BASE, conflicts, []) is False
    assert sync._wait_for_resolution("v1.0.8", {}, SHA, BASE, ["FORK.md"], []) is False  # mechanical only
    assert sync._wait_for_resolution("v1.0.8", {}, SHA, BASE, conflicts, ["scripts/fork/gate.sh"]) is False


def test_a_failed_request_for_another_base_does_not_suppress_the_resolver_for_this_one(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    sync = _sync(tmp_path, monkeypatch, {"v1.0.8": 80})
    triggered: list[str] = []
    monkeypatch.setattr(sync, "_trigger_resolver", triggered.append)
    pending = sync.state_dir / "pending_resolution.json"
    old_rid = sync._resolution_id("v1.0.8", SHA, "c" * 40)
    pending.write_text(json.dumps({"id": old_rid, "status": "failed", "failed_at": drv.now(), "triggered_at": drv.now(),
                                   "requested_at": drv.now(), "error": "blocked"}), encoding="utf-8")
    sync._request_resolution("v1.0.8", SHA, BASE, ["agent/estop.py"])
    data = json.loads(pending.read_text(encoding="utf-8"))
    assert triggered == [sync._resolution_id("v1.0.8", SHA, BASE)]
    assert data["id"] == sync._resolution_id("v1.0.8", SHA, BASE) and data["status"] == "requested" and data["error"] == ""
    # the same base asked again within the window does not fire the resolver twice
    sync._request_resolution("v1.0.8", SHA, BASE, ["agent/estop.py"])
    assert len(triggered) == 1


def test_an_acked_land_provisions_its_own_test_interpreter_when_no_report_exists(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync = _sync(tmp_path, monkeypatch, {"v1.0.8": 80})
    py = tmp_path / "venv-python"
    py.write_text("")
    calls: list[str] = []
    monkeypatch.setattr(drv.provision, "provision_testenv",
                        lambda repo, **kw: calls.append(kw["tag"]) or {"ok": True, "test_python": str(py)})
    assert sync._merged_test_python("v1.0.8", SHA, BASE) == ""  # no report and no ack: the gate cannot run
    assert calls == []
    ack = sync._ack_path("v1.0.8", SHA)
    ack.parent.mkdir(parents=True)
    ack.write_text("")
    assert sync._merged_test_python("v1.0.8", SHA, BASE) == str(py)
    assert calls == ["v1.0.8"]
