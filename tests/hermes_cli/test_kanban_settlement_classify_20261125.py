"""Settlement tests, part 3: classify a PRE-SETTLEMENT green from the tree.

t_81e176a8: 1075 of 1146 greens in a 14-day window carried ``settlement IS
NULL``, and ``unsettled`` classified those read-only from summary KEYWORDS — so
the number it printed described which writers phrased their summary a certain
way, not which landings could be proven. The tree knows better than the prose:
its publish ledger records which card put which rel in the tree.

These tests pin the pass:

* a legacy row whose own handoff names a rel the ledger attributes to THAT CARD
  is rewritten ``landed``, and its ``settlement_classified`` event names the
  ledger row (author, at_text, sha256);
* a reaped ``work/<card>/…`` path stays a deferral and still lists, with the
  path;
* a live subject with no ledger row lists ``no_proof`` (never silently green),
  and is never rewritten;
* a keyword in the prose is not evidence either way; a receipt another card
  authored is not proof; an ambiguous attribution is refused;
* the default is a dry run, re-running is a no-op, a row that already carries a
  settlement is never touched, and no past event or card body is edited.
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
    """A stand-in lane tree with one published file and an empty ledger."""
    root = tmp_path / "tree"
    (root / "harness").mkdir(parents=True)
    (root / "state").mkdir(parents=True)
    (root / "harness" / "live.py").write_text("the published bytes\n", encoding="utf-8")
    (root / "state" / "tree_edit.publishes.jsonl").write_text("", encoding="utf-8")
    return root


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ledger(tree: Path, *, card: str, rel: str, author: str | None = None,
            ambiguous: bool = False, source: str = "asserted",
            tokens: list[str] | None = None) -> None:
    """Append one publish receipt naming ``card`` for ``rel`` (as the door does).

    ``tokens`` is the ``by`` text's own token list: an ``asserted`` row is exact
    whatever its prose named, a ``first-token``/``string`` row's identity rests
    on the prose, so ``ambiguous`` there is a refusal (t_c24871c4).
    """
    path = tree / rel
    row = {
        "at": 1795600000.0, "at_text": "2026-11-25 21:19:45", "host": "test-host",
        "by": author or f"ps5-pm {card}", "by_card": card, "by_card_ambiguous": ambiguous,
        "by_card_source": source, "by_card_rule": source,
        "by_tokens": tokens if tokens is not None else [card],
        "files": [{"rel": rel, "path": str(path), "sha256": _sha(path), "size": path.stat().st_size}],
    }
    with (tree / "state" / "tree_edit.publishes.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def _complete(conn, tid, **kw):
    kb.claim_task(conn, tid)
    run_id = kb.get_task(conn, tid).current_run_id
    return kb.complete_task(conn, tid, expected_run_id=run_id, **kw)


def _legacy(conn, tid, summary: str) -> None:
    """Model the real population: a green that closed before the column existed."""
    assert _complete(conn, tid, summary="closing words replaced below")
    conn.execute("UPDATE tasks SET settlement = NULL, subject_path = NULL, "
                 "subject_sha256 = NULL, subject_state = NULL WHERE id = ?", (tid,))
    conn.execute(
        "UPDATE task_runs SET settlement = NULL, summary = ? WHERE task_id = ?",
        (summary, tid),
    )
    conn.commit()


def _row(conn, tid):
    return conn.execute(
        "SELECT status, settlement, subject_path, subject_sha256, subject_state "
        "FROM tasks WHERE id = ?", (tid,),
    ).fetchone()


def _events(conn, tid, kind: str | None = None):
    q = "SELECT kind, payload FROM task_events WHERE task_id=?"
    args: tuple = (tid,)
    if kind:
        q += " AND kind=?"
        args += (kind,)
    return conn.execute(q + " ORDER BY id", args).fetchall()


def _by_reason(rows) -> dict:
    return {r["id"]: r for r in rows}


def _profile_roots(monkeypatch: pytest.MonkeyPatch, roots: list[str]) -> None:
    from hermes_cli import config as hermes_config

    real = hermes_config.load_config
    monkeypatch.setattr(
        hermes_config, "load_config",
        lambda: {**(real() or {}), "kanban": {"settlement_roots": roots}},
    )


# --------------------------------------------------------------------------
# the rewrite: only a receipt, and only for the card it names
# --------------------------------------------------------------------------


def test_receipt_from_the_card_settles_the_row_and_names_the_ledger(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="published through the door", assignee="worker")
        _legacy(conn, tid, f"Published harness/live.py through the door; receipt {tid}.")
        _ledger(tree, card=tid, rel="harness/live.py")

        # Dry run first: the default must write nothing at all.
        decisions = kb.classify_settlements(conn, days=14, apply=False)
        assert {d["id"]: d for d in decisions}[tid]["action"] == "rewrite"
        assert _row(conn, tid)["settlement"] is None
        assert _events(conn, tid, "settlement_classified") == []

        decisions = kb.classify_settlements(conn, days=14, apply=True)
        decision = {d["id"]: d for d in decisions}[tid]
        assert decision["action"] == "rewrite" and decision["basis"] == "receipt_by_card"
        row = _row(conn, tid)
        assert row["settlement"] == "landed"
        assert row["subject_state"] == "present"
        assert row["subject_path"] == str(tree / "harness" / "live.py")
        assert row["subject_sha256"] is None       # the ledger sha is not a live claim

        event = json.loads(_events(conn, tid, "settlement_classified")[0]["payload"])
        assert event["from"] is None and event["to"] == "landed"
        assert event["basis"] == "receipt_by_card"
        assert event["ledger_author"] == f"ps5-pm {tid}"
        assert event["ledger_at_text"] == "2026-11-25 21:19:45"
        assert event["ledger_sha256"] == _sha(tree / "harness" / "live.py")
        assert event["ledger_by_card_source"] == "asserted"
        assert event["subject_rel"] == "harness/live.py"
        assert event["prose_path"] == "harness/live.py"

        # A settled row is not a candidate any more: the pass is a no-op.
        again = kb.classify_settlements(conn, days=14, apply=True)
        assert {d["id"]: d for d in again}.get(tid) is None
        assert len(_events(conn, tid, "settlement_classified")) == 1


def test_reaped_work_path_stays_a_deferral_and_still_lists(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="staged in scratch", assignee="worker")
        scratch = f"work/{tid}/EVIDENCE.md"
        _legacy(conn, tid, f"Wrote {scratch}, nothing was written to the tree")

        decision = {d["id"]: d for d in kb.classify_settlements(conn, days=14, apply=True)}[tid]
        assert decision["action"] == "leave" and decision["reason"] == "subject_absent"
        assert _row(conn, tid)["settlement"] is None
        assert _events(conn, tid, "settlement_classified") == []

        listed = _by_reason(kb.unsettled_greens(conn, days=14))[tid]
        assert listed["reason"] == "subject_absent"
        assert listed["subject_state"] == "absent"
        assert listed["subject_path"] == scratch      # the path it named, not a guess


def test_present_subject_without_a_receipt_is_no_proof_not_a_pass(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="edited a file nobody recorded", assignee="worker")
        _legacy(conn, tid, "Touched harness/live.py and called it done")
        other = kb.create_task(conn, title="a sibling published it", assignee="worker")
        # The live bytes belong to ANOTHER card: that is not this card's landing.
        _ledger(tree, card=other, rel="harness/live.py")

        decision = {d["id"]: d for d in kb.classify_settlements(conn, days=14, apply=True)}[tid]
        assert decision["action"] == "leave" and decision["reason"] == "no_proof"
        assert _row(conn, tid)["settlement"] is None

        listed = _by_reason(kb.unsettled_greens(conn, days=14))[tid]
        assert listed["reason"] == "no_proof"
        assert listed["subject_state"] == "unresolved"
        assert listed["live_publisher"]["by_card"] == other


def test_deferral_prose_is_not_evidence_either_way(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        a = kb.create_task(conn, title="says nothing was written, but published", assignee="w")
        _legacy(conn, a, "harness/live.py is in the tree; nothing was written elsewhere")
        b = kb.create_task(conn, title="says landed, but no receipt", assignee="w")
        _legacy(conn, b, "Landed harness/live.py, bytes on disk, verified")
        _ledger(tree, card=a, rel="harness/live.py")

        decisions = {d["id"]: d for d in kb.classify_settlements(conn, days=14, apply=True)}
        # The deferral PHRASE does not stop a proven landing ...
        assert decisions[a]["action"] == "rewrite"
        # ... and a confident PHRASE does not stand in for a receipt.
        assert decisions[b]["action"] == "leave" and decisions[b]["reason"] == "no_proof"


def test_ambiguous_attribution_and_foreign_ledger_prove_nothing(
    kanban_home: Path, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Where the identity RESTS ON THE PROSE, 2+ tokens is not proof.

    (An ``asserted`` row is exempt — the publishing process named the card, so
    its prose's ambiguity cannot refuse it: see
    ``test_kanban_settlement_attribution_20261125.py``, t_c24871c4.)
    """
    other_tree = tmp_path / "other-tree"
    (other_tree / "harness").mkdir(parents=True)
    (other_tree / "state").mkdir(parents=True)
    (other_tree / "harness" / "live.py").write_text("someone else's bytes\n", encoding="utf-8")
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        ambiguous = kb.create_task(conn, title="attribution the ledger doubts", assignee="w")
        _legacy(conn, ambiguous, "Published harness/live.py")
        _ledger(tree, card=ambiguous, rel="harness/live.py", ambiguous=True,
                source="first-token", tokens=[ambiguous, "t_ffffffff"])

        foreign = kb.create_task(conn, title="receipt from another lane's ledger", assignee="w")
        _legacy(conn, foreign, "Published harness/live.py")
        foreign_ledger = other_tree / "state" / "tree_edit.publishes.jsonl"
        foreign_ledger.write_text("", encoding="utf-8")

        decisions = {d["id"]: d for d in kb.classify_settlements(
            conn, days=14, apply=True,
            receipts=[str(tree / "state" / "tree_edit.publishes.jsonl"), str(foreign_ledger)],
        )}
        assert decisions[ambiguous]["action"] == "leave"
        assert decisions[foreign]["action"] == "leave"
        assert _row(conn, ambiguous)["settlement"] is None


# --------------------------------------------------------------------------
# what the pass must never do
# --------------------------------------------------------------------------


def test_a_recorded_settlement_is_never_rewritten(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="declared a deferral", assignee="worker")
        assert _complete(conn, tid, summary="Armed the lander; publish is queued",
                         settlement="deferred", subject="harness/live.py")
        _ledger(tree, card=tid, rel="harness/live.py")
        before = _row(conn, tid)
        decisions = {d["id"]: d for d in kb.classify_settlements(conn, days=14, apply=True)}
        assert tid not in decisions
        assert _row(conn, tid)["settlement"] == "deferred"
        assert _row(conn, tid)["subject_path"] == before["subject_path"]
        assert _events(conn, tid, "settlement_classified") == []


def test_the_pass_edits_no_body_and_no_past_event(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="has a body and history", assignee="worker")
        kb.add_comment(conn, tid, author="ps5-pm", body="the opening post")
        _legacy(conn, tid, "Published harness/live.py")
        _ledger(tree, card=tid, rel="harness/live.py")
        body_before = conn.execute("SELECT body FROM tasks WHERE id=?", (tid,)).fetchone()["body"]
        events_before = [(e["kind"], e["payload"]) for e in _events(conn, tid)]
        comments_before = conn.execute(
            "SELECT body FROM task_comments WHERE task_id=?", (tid,)).fetchall()

        kb.classify_settlements(conn, days=14, apply=True)

        after = [(e["kind"], e["payload"]) for e in _events(conn, tid)]
        assert after[:len(events_before)] == events_before   # nothing rewritten
        assert [e[0] for e in after[len(events_before):]] == ["settlement_classified"]
        assert conn.execute("SELECT body FROM tasks WHERE id=?", (tid,)).fetchone()["body"] == body_before
        assert conn.execute(
            "SELECT body FROM task_comments WHERE task_id=?", (tid,)).fetchall() == comments_before


# --------------------------------------------------------------------------
# the surface: every legacy row says WHY it is listed
# --------------------------------------------------------------------------


def test_unsettled_names_a_reason_for_every_legacy_row(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        proven = kb.create_task(conn, title="provable", assignee="w")
        _legacy(conn, proven, "Published harness/live.py")
        _ledger(tree, card=proven, rel="harness/live.py")
        silent = kb.create_task(conn, title="names no path", assignee="w")
        _legacy(conn, silent, "Reviewed the census and filed the successor")
        reaped = kb.create_task(conn, title="scratch was reaped", assignee="w")
        _legacy(conn, reaped, "Staged work/t_deadbeef/EVIDENCE.md")

        rows = _by_reason(kb.unsettled_greens(conn, days=14))
        assert rows[proven]["reason"] == "provable"
        assert rows[silent]["reason"] == "no_subject"
        assert rows[reaped]["reason"] == "subject_absent"
        # Silence is not a pass: only a receipt takes a row off the list.
        assert {r["reason"] for r in rows.values()} <= {
            "provable", "no_subject", "no_proof", "subject_absent"}

        # After the pass the provable row is a landing and leaves the surface.
        kb.classify_settlements(conn, days=14, apply=True)
        rows = _by_reason(kb.unsettled_greens(conn, days=14))
        assert proven not in rows
        assert set(rows) == {silent, reaped}


def test_assignee_filter_bounds_the_writes_to_one_lane(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        mine = kb.create_task(conn, title="this lane's card", assignee="ps5-pm")
        _legacy(conn, mine, "Published harness/live.py")
        _ledger(tree, card=mine, rel="harness/live.py")
        other = kb.create_task(conn, title="another lane's card", assignee="other-pm")
        _legacy(conn, other, "Published harness/live.py")
        _ledger(tree, card=other, rel="harness/live.py")

        decisions = {d["id"]: d for d in kb.classify_settlements(
            conn, days=14, assignees=["ps5-pm"], apply=True)}
        assert set(decisions) == {mine}
        assert _row(conn, mine)["settlement"] == "landed"
        assert _row(conn, other)["settlement"] is None       # untouched, still unproven


def test_ledgerless_reader_never_calls_a_row_provable(
    kanban_home: Path, tree: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _profile_roots(monkeypatch, [str(tree)])
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="would be provable", assignee="w")
        _legacy(conn, tid, "Published harness/live.py")
        _ledger(tree, card=tid, rel="harness/live.py")
        rows = _by_reason(kb.unsettled_greens(conn, days=14, ledger=False))
        assert rows[tid]["reason"] == "no_proof"
        rows = _by_reason(kb.unsettled_greens(conn, days=14, check_disk=False))
        assert rows[tid]["reason"] == "no_proof"
