"""Retirement path: ``kanban_archive`` (orchestrator) and ``kanban_retire`` (declaration).

The wall these tests pin (kanban t_76fbded5, 2026-11-27):

  * the ``hermes kanban archive`` CLI is refused for a fenced descendant
    (``hermes_cli/kanban.py::_DELEGATED_CHILD_DENIED_ACTIONS``) — that fence stays;
  * ``kanban_block`` and friends refuse a sibling card
    (``_enforce_worker_task_ownership``), so before this path a lane worker had NO
    sanctioned way to retire a card it had PROVEN junk.

Covered here:
  * orchestrator archive writes an ``archived`` event naming the actor and reason;
  * negative controls — a dispatched worker and a delegate_task child are refused;
  * a worker's declaration lands in the board's ``retirement-queue.json`` plus a
    ``retirement_declared`` event on its own card, and the target is untouched;
  * the orchestrator applier archives the declared card (actor + reason + declarer),
    clears the queue, and is idempotent;
  * a declaration never kills a live worker (``deferred_running``).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _isolate(monkeypatch, tmp_path):
    """A private Kanban home (board + workspace), with no worker/delegate identity."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_PROFILE", "test-lane")
    monkeypatch.delenv("HERMES_SESSION_ID", raising=False)
    # A worker/delegate marker or task pin inherited from the runner would turn the
    # "orchestrator" fixture into a worker and make these tests prove nothing.
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_RUN_ID", raising=False)
    monkeypatch.delenv("HERMES_DELEGATED_CHILD_CONTEXT", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_BOARD", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    kb._INITIALIZED_PATHS.clear()
    kbc._INITIALIZED_PATHS.clear()
    kb.init_db()
    return home


@pytest.fixture
def board(monkeypatch, tmp_path):
    """Orchestrator scope: a private board with two idle cards."""
    _isolate(monkeypatch, tmp_path)
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    conn = kbc.connect()
    try:
        ids = [
            kb.create_task(conn, title="fixture leak A", assignee="test-lane"),
            kb.create_task(conn, title="fixture leak B", assignee="test-lane"),
        ]
    finally:
        conn.close()
    return ids


@pytest.fixture
def worker(monkeypatch, tmp_path):
    """Dispatcher-worker scope: own card + a sibling, HERMES_KANBAN_TASK pinned."""
    _isolate(monkeypatch, tmp_path)
    from hermes_cli import kanban_db as kb
    from hermes_cli import kanban_db_connect as kbc

    conn = kbc.connect()
    try:
        own = kb.create_task(conn, title="declaring card", assignee="test-lane")
        sibling = kb.create_task(conn, title="leaked fixture card", assignee="test-lane")
        kb.claim_task(conn, own)
        run_id = kb._current_run_id(conn, own)
    finally:
        conn.close()
    monkeypatch.setenv("HERMES_KANBAN_TASK", own)
    monkeypatch.setenv("HERMES_KANBAN_RUN_ID", str(run_id))
    return own, sibling


def _conn():
    from hermes_cli import kanban_db_connect as kbc
    return kbc.connect()


def _events(tid, kind):
    from hermes_cli import kanban_db as kb
    with _conn() as conn:
        return [e for e in kb.list_events(conn, tid) if e.kind == kind]


def _status(tid):
    from hermes_cli import kanban_db as kb
    with _conn() as conn:
        return kb.get_task(conn, tid).status


# ---------------------------------------------------------------------------
# kanban_archive — orchestrator surface
# ---------------------------------------------------------------------------

def test_archive_writes_actor_and_reason(board):
    from tools import kanban_tools as kt

    a, b = board
    out = json.loads(kt._handle_archive({
        "task_ids": [a, b],
        "reason": "leaked fixture mint: accuses harness/late.py, absent from the live tree",
    }))
    assert out["ok"] is True
    assert sorted(out["archived"]) == sorted([a, b])
    assert out["skipped"] == []
    assert out["actor"] == "test-lane"

    for tid in (a, b):
        assert _status(tid) == "archived"
        archived = _events(tid, "archived")
        assert len(archived) == 1
        payload = json.loads(archived[0].payload or "null") if isinstance(archived[0].payload, str) \
            else archived[0].payload
        assert payload["actor"] == "test-lane"
        assert "harness/late.py" in payload["reason"]


def test_archive_requires_a_reason(board):
    from tools import kanban_tools as kt

    a, _b = board
    out = json.loads(kt._handle_archive({"task_ids": [a], "reason": "   "}))
    assert "error" in out
    assert "reason is required" in out["error"]
    assert _status(a) != "archived"


def test_archive_reports_already_archived_without_a_second_event(board):
    from tools import kanban_tools as kt

    a, _b = board
    kt._handle_archive({"task_ids": [a], "reason": "first"})
    out = json.loads(kt._handle_archive({"task_ids": [a], "reason": "second"}))
    assert out["archived"] == []
    assert out["skipped"] == [{"task_id": a, "why": "already archived"}]
    assert len(_events(a, "archived")) == 1


def test_archive_refused_for_a_dispatched_worker(worker):
    """NEGATIVE CONTROL: a worker scoped to its own card cannot retire a sibling."""
    from tools import kanban_tools as kt

    _own, sibling = worker
    out = json.loads(kt._handle_archive({"task_ids": [sibling], "reason": "junk"}))
    assert "error" in out
    assert "orchestrator-only" in out["error"]
    assert _status(sibling) != "archived"


def test_archive_refused_for_a_delegate_child(board, monkeypatch):
    """NEGATIVE CONTROL: a delegate_task child inherits the process env, not ownership."""
    from agent.delegation_context import delegated_child_context
    from tools import kanban_tools as kt

    a, _b = board
    with delegated_child_context("child-session"):
        out = json.loads(kt._handle_archive({"task_ids": [a], "reason": "junk"}))
    assert "error" in out
    assert "delegate_task child" in out["error"]
    assert _status(a) != "archived"


def test_archive_is_hidden_from_workers_and_visible_to_orchestrators(monkeypatch):
    from tools import kanban_tools as kt

    monkeypatch.setattr(kt, "_profile_has_kanban_toolset", lambda: True)
    monkeypatch.delenv("HERMES_KANBAN_TASK", raising=False)
    assert kt._check_kanban_orchestrator_mode() is True
    monkeypatch.setenv("HERMES_KANBAN_TASK", "t_x")
    assert kt._check_kanban_orchestrator_mode() is False
    # The worker-facing handoff must stay visible to workers.
    assert kt._check_kanban_mode() is True


# ---------------------------------------------------------------------------
# kanban_retire — the worker's declaration
# ---------------------------------------------------------------------------

def test_retire_declares_and_leaves_the_target_alone(worker):
    from hermes_cli import kanban_retire as kr
    from tools import kanban_tools as kt

    own, sibling = worker
    out = json.loads(kt._handle_retire({
        "task_ids": [sibling],
        "reason": "fixture leak: harness/late.py is absent from the live tree",
    }))
    assert out["ok"] is True
    assert out["queued"] == [sibling]
    assert out["source_card"] == own
    assert out["declared_by"] == "test-lane"

    # The target is untouched: a declaration is not an archive.
    assert _status(sibling) != "archived"

    queue = Path(out["queue"])
    assert queue.name == kr.QUEUE_NAME
    entries = json.loads(queue.read_text())
    assert [e["task_id"] for e in entries] == [sibling]
    assert entries[0]["requested_by"] == "test-lane"
    assert entries[0]["source_card"] == own

    # ...and the declaration is on the declaring card's own record.
    declared = _events(own, kr.DECLARED_EVENT)
    assert len(declared) == 1
    payload = json.loads(declared[0].payload) if isinstance(declared[0].payload, str) else declared[0].payload
    assert payload["task_ids"] == [sibling]


def test_retire_is_idempotent(worker):
    from tools import kanban_tools as kt

    _own, sibling = worker
    args = {"task_ids": [sibling], "reason": "same defect"}
    kt._handle_retire(dict(args))
    out = json.loads(kt._handle_retire(dict(args)))
    assert out["queued"] == []
    assert out["already_declared"] == [sibling]


def test_retire_refuses_the_callers_own_card(worker):
    from tools import kanban_tools as kt

    own, _sibling = worker
    out = json.loads(kt._handle_retire({"task_ids": [own], "reason": "meh"}))
    assert "error" in out
    assert "YOUR card" in out["error"]


def test_retire_refused_for_a_delegate_child(worker):
    from agent.delegation_context import delegated_child_context
    from tools import kanban_tools as kt

    _own, sibling = worker
    with delegated_child_context("child-session"):
        out = json.loads(kt._handle_retire({"task_ids": [sibling], "reason": "junk"}))
    assert "error" in out
    assert "delegate_task child" in out["error"]


# ---------------------------------------------------------------------------
# The applier (orchestrator identity)
# ---------------------------------------------------------------------------

def test_apply_archives_declared_cards_and_clears_the_queue(worker):
    from hermes_cli import kanban_retire as kr
    from tools import kanban_tools as kt

    own, sibling = worker
    kt._handle_retire({"task_ids": [sibling], "reason": "leaked fixture mint"})

    with _conn() as conn:
        outcomes = kr.apply_declared_retirements(conn, actor="dispatcher")
    assert [o["outcome"] for o in outcomes] == ["archived"]
    assert _status(sibling) == "archived"

    payload = _event_payload(sibling, "archived")
    assert payload["actor"] == "dispatcher"
    assert payload["reason"] == "leaked fixture mint"
    assert payload["declared_by"] == "test-lane"

    # Queue drained; a second tick is a no-op.
    with _conn() as conn:
        assert kr.read_queue(kr.queue_path(conn)) == []
        assert kr.apply_declared_retirements(conn, actor="dispatcher") == []

    # The declaring card is NOT retired by its own declaration.
    assert _status(own) != "archived"


def test_apply_defers_a_running_card(worker):
    """A declaration must never kill a live worker."""
    from hermes_cli import kanban_retire as kr
    from tools import kanban_tools as kt

    _own, sibling = worker
    kt._handle_retire({"task_ids": [sibling], "reason": "junk"})
    with _conn() as conn:
        conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (sibling,))
        conn.commit()
        outcomes = kr.apply_declared_retirements(conn, actor="dispatcher")
        assert [o["outcome"] for o in outcomes] == ["deferred_running"]
        assert _status(sibling) == "running"
        assert [e["task_id"] for e in kr.read_queue(kr.queue_path(conn))] == [sibling]


def test_apply_drops_unknown_and_already_archived(worker):
    from hermes_cli import kanban_retire as kr

    _own, sibling = worker
    with _conn() as conn:
        kr.declare_retirements(conn, ["t_does-not-exist", sibling], reason="cleanup",
                               requested_by="test-lane", source_card="t_source")
        outcomes = kr.apply_declared_retirements(conn, actor="cron-tick")
        assert [o["outcome"] for o in outcomes] == ["unknown_task", "archived"]
        # Both entries leave the queue: one applied, one unmatchable.
        assert kr.read_queue(kr.queue_path(conn)) == []
        # An already-archived declaration is a no-op, not a second archive event.
        kr.declare_retirements(conn, [sibling], reason="again", requested_by="test-lane")
        assert [o["outcome"] for o in kr.apply_declared_retirements(conn, actor="cron-tick")] \
            == ["already_archived"]
        assert kr.read_queue(kr.queue_path(conn)) == []


def test_declare_refuses_empty_and_oversized_batches(worker):
    from hermes_cli import kanban_retire as kr

    _own, _sibling = worker
    with _conn() as conn:
        with pytest.raises(ValueError):
            kr.declare_retirements(conn, [], reason="x", requested_by="test-lane")
        with pytest.raises(ValueError):
            kr.declare_retirements(conn, ["a"], reason="  ", requested_by="test-lane")
        with pytest.raises(ValueError):
            kr.declare_retirements(conn, [f"t_{n}" for n in range(kr.MAX_DECLARATIONS_PER_CALL + 1)],
                                   reason="x", requested_by="test-lane")
        assert kr.read_queue(kr.queue_path(conn)) == []


def test_dispatch_tick_applies_declared_retirements(worker):
    """The dispatcher (the board's orchestrator) applies the queue on its own tick."""
    from hermes_cli import kanban_db_dispatch as kbd
    from tools import kanban_tools as kt

    _own, sibling = worker
    kt._handle_retire({"task_ids": [sibling], "reason": "leaked fixture mint"})
    with _conn() as conn:
        result = kbd.dispatch_once(conn, max_spawn=0)
    assert [o["task_id"] for o in result.declared_retired] == [sibling]
    assert _status(sibling) == "archived"
    assert _event_payload(sibling, "archived")["actor"] == "dispatcher"


def test_archive_without_audit_fields_keeps_the_payload_less_event(board):
    """Back-compat: the CLI/dashboard call ``archive_task`` with no audit fields."""
    from hermes_cli import kanban_db as kb

    a, _b = board
    with _conn() as conn:
        assert kb.archive_task(conn, a) is True
        event = next(e for e in kb.list_events(conn, a) if e.kind == "archived")
    assert event.payload in (None, "", "null")


def _event_payload(tid, kind):
    events = _events(tid, kind)
    assert len(events) == 1, f"{tid}: expected one {kind} event, got {len(events)}"
    raw = events[0].payload
    return json.loads(raw) if isinstance(raw, str) else raw
