"""Settlement tests, part 2: a tree-relative subject is not an absent one.

t_dc72161c: every green in a 14-day window read ``deferred/subject_absent``
because completion resolved the handoff's relative subject against the card's
scratch workspace (which holds no tree). These tests pin the repair:

* a relative subject resolves against the DECLARED lane roots — the profile's
  ``kanban.settlement_roots``, the board's ``settlement_roots``/``default_workdir``,
  or ``$KANBAN_LANE_ROOT`` — and is recorded as the ABSOLUTE path it resolved to;
* a spelling that resolves under several roots with different bytes fails CLOSED
  (``deferred/subject_ambiguous``) unless the handoff's own sha picks one;
* a subject the reader cannot re-measure reads ``unresolved``, never a stale
  recorded ``absent``;
* ``reconcile_settlements`` rewrites ``settlement='landed'`` ONLY for rows whose
  closing event says the deferral came from an unresolved spelling AND whose
  bytes are proven (live sha, or the tree's publish receipt) — never for a card
  that declared a deferral, and never without leaving an event.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated HERMES_HOME with an empty kanban DB and no declared lane roots."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for var in ("KANBAN_LANE_ROOT", "HERMES_KANBAN_LANE_ROOT",
                "HERMES_KANBAN_HOME", "HERMES_KANBAN_DB"):
        monkeypatch.delenv(var, raising=False)
    kb.init_db()
    return home


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A stand-in lane tree holding one published file."""
    root = tmp_path / "tree"
    (root / "harness").mkdir(parents=True)
    (root / "harness" / "live.py").write_text("the published bytes\n", encoding="utf-8")
    return root


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _complete(conn, tid, **kw):
    kb.claim_task(conn, tid)
    run_id = kb.get_task(conn, tid).current_run_id
    return kb.complete_task(conn, tid, expected_run_id=run_id, **kw)


def _row(conn, tid):
    return conn.execute(
        "SELECT status, settlement, subject_path, subject_sha256, subject_state "
        "FROM tasks WHERE id = ?", (tid,),
    ).fetchone()


def _payload(conn, tid, kind="completed"):
    row = conn.execute(
        "SELECT payload FROM task_events WHERE task_id=? AND kind=? ORDER BY id DESC LIMIT 1",
        (tid, kind),
    ).fetchone()
    return json.loads(row["payload"]) if row and row["payload"] else {}


def _write_board_roots(home: Path, roots: list[str]) -> None:
    path = home / "kanban" / "boards" / "default" / "board.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"slug": "default", "settlement_roots": roots}), encoding="utf-8")


def _profile_roots(monkeypatch: pytest.MonkeyPatch, roots: list[str]) -> None:
    from hermes_cli import config as hermes_config

    real = hermes_config.load_config
    monkeypatch.setattr(
        hermes_config, "load_config",
        lambda: {**(real() or {}), "kanban": {"settlement_roots": roots}},
    )


# --------------------------------------------------------------------------
# completion: the spelling must not decide the settlement
# --------------------------------------------------------------------------


def test_relative_subject_resolves_against_profile_roots(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="land a tree-relative file", assignee="worker")
        assert _complete(
            conn, tid, summary="The guard is in the tree and measured",
            settlement="landed", subject="harness/live.py",
        )
        row = _row(conn, tid)
        assert row["settlement"] == "landed"
        assert row["subject_state"] == "present"
        # The ANSWER is recorded, not the spelling: no later reader needs the root.
        assert row["subject_path"] == str(tree / "harness" / "live.py")
        assert _payload(conn, tid)["settlement_source"] == "declared"


def test_relative_subject_resolves_against_board_roots(
    kanban_home: Path, tree: Path,
) -> None:
    _write_board_roots(kanban_home, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="land via the board's root", assignee="worker")
        assert _complete(
            conn, tid, summary="Wrote it", settlement="landed", subject="harness/live.py",
        )
        row = _row(conn, tid)
        assert row["settlement"] == "landed"
        assert row["subject_state"] == "present"


def test_relative_subject_absent_still_defers_even_with_roots(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="claim bytes nobody wrote", assignee="worker")
        assert _complete(
            conn, tid, summary="The file is in the tree",
            settlement="landed", subject="harness/never-written.py",
        )
        row = _row(conn, tid)
        assert row["settlement"] == "deferred"
        assert row["subject_state"] == "absent"
        assert _payload(conn, tid)["settlement_source"] == "subject_absent"
        rows = {r["id"]: r for r in kb.unsettled_greens(conn, days=14, check_disk=True)}
        assert tid in rows                       # a deferral is never a pass
        assert rows[tid]["subject_state"] == "absent"


def test_ambiguous_relative_subject_fails_closed(
    kanban_home: Path, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    other = tmp_path / "other-tree"
    (other / "harness").mkdir(parents=True)
    (other / "harness" / "live.py").write_text("different bytes\n", encoding="utf-8")
    _profile_roots(monkeypatch, [str(tree), str(other)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="ambiguous spelling, no sha", assignee="worker")
        assert _complete(
            conn, tid, summary="Wrote it", settlement="landed", subject="harness/live.py",
        )
        row = _row(conn, tid)
        assert row["settlement"] == "deferred"
        assert row["subject_state"] == "ambiguous"
        assert _payload(conn, tid)["settlement_source"] == "subject_ambiguous"

        # The handoff's own sha picks the tree: same spelling, verified.
        tid2 = kb.create_task(conn, title="ambiguous spelling, sha picks", assignee="worker")
        assert _complete(
            conn, tid2, summary="Wrote it", settlement="landed", subject="harness/live.py",
            subject_sha256=_sha(tree / "harness" / "live.py")[:16],
        )
        row2 = _row(conn, tid2)
        assert row2["settlement"] == "landed"
        assert row2["subject_path"] == str(tree / "harness" / "live.py")


def test_unsettled_never_echoes_a_recorded_absent_it_cannot_re_measure(
    kanban_home: Path, tree: Path,
) -> None:
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="landed before the roots existed", assignee="worker")
        # Model the pre-fix row exactly: no root declared at completion, so the
        # relative spelling could not be resolved and 'absent' was recorded.
        assert _complete(
            conn, tid, summary="Wrote it", settlement="landed", subject="harness/live.py",
        )
        assert _row(conn, tid)["settlement"] == "deferred"
        assert _row(conn, tid)["subject_state"] == "absent"
        # No roots at all: the reader must NOT repeat the stale 'absent'.
        rows = {r["id"]: r for r in kb.unsettled_greens(conn, days=14, check_disk=True, roots=[])}
        assert rows[tid]["subject_state"] == "unresolved"
        assert rows[tid]["recorded_state"] == "absent"
        # With the root, the same row measures: present, sha matches.
        rows = {r["id"]: r for r in kb.unsettled_greens(conn, days=14, roots=[str(tree)])}
        assert rows[tid]["subject_state"] == "present"


# --------------------------------------------------------------------------
# the backfill
# --------------------------------------------------------------------------


def test_reconcile_rewrites_only_proven_spelling_downgrades(
    kanban_home: Path, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = tree / "harness" / "live.py"
    live_sha = _sha(live)
    moved = tree / "harness" / "moved.py"
    moved.write_text("first bytes\n", encoding="utf-8")
    moved_sha = _sha(moved)

    # No roots at completion: every relative subject is recorded absent, exactly
    # as the live board's 14 rows were.
    with kbc.connect() as conn:
        landed_live = kb.create_task(conn, title="live sha", assignee="worker")
        assert _complete(
            conn, landed_live, summary="Wrote it", settlement="landed",
            subject="harness/live.py", subject_sha256=live_sha,
        )
        superseded = kb.create_task(conn, title="since superseded", assignee="worker")
        assert _complete(
            conn, superseded, summary="Wrote it", settlement="landed",
            subject="harness/moved.py", subject_sha256=moved_sha,
        )
        declared = kb.create_task(conn, title="declared deferral", assignee="worker")
        assert _complete(
            conn, declared, summary="Armed the lander; the publish is queued",
            settlement="deferred", subject="harness/live.py",
        )
        absent = kb.create_task(conn, title="never written", assignee="worker")
        assert _complete(
            conn, absent, summary="Wrote it", settlement="landed",
            subject="harness/never-written.py",
        )
        for tid in (landed_live, superseded, absent):
            assert _row(conn, tid)["settlement"] == "deferred"

        # A sibling lands on top of `moved.py`; the card's own bytes live on only
        # in the tree's publish ledger.
        moved.write_text("second bytes, a later card\n", encoding="utf-8")
        ledger = tmp_path / "publishes.jsonl"
        ledger.write_text(json.dumps({
            "at_text": "2026-11-25 21:19:45", "by_card": superseded, "by": f"ps5-pm {superseded}",
            "files": [{"rel": "harness/moved.py", "path": str(moved),
                       "sha256": moved_sha, "replaced": "absent", "size": 13}],
        }) + "\n", encoding="utf-8")

        # DRY RUN writes nothing.
        dry = {d["id"]: d for d in kb.reconcile_settlements(
            conn, days=14, roots=[str(tree)], receipts=[str(ledger)], apply=False)}
        assert dry[landed_live]["action"] == "rewrite"
        assert dry[superseded]["action"] == "rewrite"
        for tid in (landed_live, superseded, declared, absent):
            assert _row(conn, tid)["settlement"] == "deferred"

        decisions = {d["id"]: d for d in kb.reconcile_settlements(
            conn, days=14, roots=[str(tree)], receipts=[str(ledger)], apply=True)}

        assert decisions[landed_live]["basis"] == "live_sha"
        assert _row(conn, landed_live)["settlement"] == "landed"
        assert _row(conn, landed_live)["subject_path"] == str(live)
        event = _payload(conn, landed_live, "settlement_reconciled")
        assert event["from"] == "deferred" and event["to"] == "landed"
        assert event["basis"] == "live_sha"
        assert event["recorded_sha256"] == live_sha

        assert decisions[superseded]["basis"] == "receipt"
        assert _row(conn, superseded)["settlement"] == "landed"
        event = _payload(conn, superseded, "settlement_reconciled")
        assert event["receipt"]["by_card"] == superseded
        assert event["live_sha256"] != event["recorded_sha256"]

        # A card that DECLARED a deferral is never turned into a pass ...
        assert decisions[declared]["action"] == "leave"
        assert _row(conn, declared)["settlement"] == "deferred"
        assert _payload(conn, declared, "settlement_reconciled") == {}
        # ... and neither is one whose subject is still absent.
        assert decisions[absent]["action"] == "leave"
        assert _row(conn, absent)["settlement"] == "deferred"

        rows = {r["id"]: r for r in kb.unsettled_greens(conn, days=14, roots=[str(tree)])}
        assert landed_live not in rows and superseded not in rows
        assert declared in rows and absent in rows


def test_reconcile_leaves_a_resolved_row_without_proof(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Present, recorded sha, live bytes DIFFER, no receipt: no rewrite."""
    stale_sha = hashlib.sha256(b"bytes that were never live\n").hexdigest()
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="unprovable", assignee="worker")
        assert _complete(
            conn, tid, summary="Wrote it", settlement="landed",
            subject="harness/never-there.py",
        )
        conn.execute(
            "UPDATE tasks SET subject_path='harness/live.py', subject_sha256=? WHERE id=?",
            (stale_sha, tid),
        )
        conn.commit()
        decisions = {d["id"]: d for d in kb.reconcile_settlements(
            conn, days=14, roots=[str(tree)], receipts=[], apply=True)}
        assert decisions[tid]["action"] == "leave"
        assert "no proof of landing" in decisions[tid]["reason"]
        assert _row(conn, tid)["settlement"] == "deferred"
