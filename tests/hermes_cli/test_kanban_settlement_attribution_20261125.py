"""Settlement tests, part 4: WHO the ledger says wrote it, and why it says nothing.

t_c24871c4: 37 of the 329 ``no_proof`` greens changed a named file INSIDE their
own run window and still had no receipt naming them. Splitting them from the
ledger alone found three different defects behind one word:

* a receipt that NAMED the card was refused by our own rule — the row was an
  ``asserted`` repair publish whose ``by`` text named 2+ cards, and
  ``_receipt_proves`` read ``by_card_ambiguous`` as a refusal even where the
  identity never rested on the prose (``tree_edit._exact_card``, t_60f3ff4c).
  Three live rows (``t_97e4a641`` and siblings) sat unproven with their own
  receipt in hand;
* a ``by_card`` that is a bare profile name (``ps5-pm``) is not a card: keyed
  against a task id it could never match, so it failed silently instead of
  being named ``by_card_ambiguous``;
* the ledger is a WINDOW: the door trims it to its newest 400 rows and keeps
  the dropped receipt in ``state/tree_edit.latest.json``. Ten of the 23
  "silent" rows are receipts the ring forgot, not writes nobody recorded.

These tests pin the attribution surface (``settlement_attribution``), the two
proof fixes, and the rule that a touched file is a LEAD, never a landing.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc


@pytest.fixture
def kanban_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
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
    root = tmp_path / "tree"
    for sub in ("harness/tests", "tools", "work", "state"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    (root / "state" / "tree_edit.publishes.jsonl").write_text("", encoding="utf-8")
    return root


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ledger_row(tree: Path, *, rel: str, at: float = 1795600000.0, **identity) -> None:
    """Append one receipt exactly as ``tree_edit._by_identity`` writes it."""
    path = tree / rel
    row = {
        "at": at, "at_text": "2026-11-25 21:19:45", "host": "test-host",
        "by_tokens": [], "by_card_ambiguous": False,
        "files": [{"rel": rel, "path": str(path), "sha256": _sha(path),
                   "size": path.stat().st_size}],
    }
    row.update(identity)
    row.setdefault("by", f"ps5-pm {row.get('by_card', '')}".strip())
    with (tree / "state" / "tree_edit.publishes.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def _floor_memory(tree: Path, *, rel: str, by: str, at: float, at_text: str) -> None:
    """The door's floor memory: one entry per path, the newest publish it had."""
    path = tree / "state" / "tree_edit.latest.json"
    data = {"files": {}, "updated_at": at, "updated_text": at_text}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    data["files"][rel] = {
        "at": at, "at_text": at_text, "by": by,
        "sha256": _sha(tree / rel), "size": (tree / rel).stat().st_size,
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def _watch(tree: Path, *, beat_at: float | None = None) -> Path:
    """The watch's own statement: harness/ is marked for WRITES, work/+state/ for deletes."""
    log = tree / "state" / "tree_edit.write_watch.jsonl"
    status = {
        "dirs": [str(tree / "harness"), str(tree / "tools")],
        "delete_dirs": [str(tree / "work"), str(tree / "state")],
        "ring": {"path": str(log)}, "beat_s": 30.0, "verdict": "LIVE",
    }
    (tree / "state" / "tree_edit.write_watch.status.json").write_text(
        json.dumps(status), encoding="utf-8")
    rows = []
    if beat_at is not None:
        rows.append({"event": "beat", "ts": beat_at, "pid": 1})
    rows.append({"event": "beat", "ts": beat_at - 3600 if beat_at else 0, "pid": 1})
    log.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return log


def _legacy_touched(conn, tid: str, path: Path, summary: str) -> float:
    """A green whose subject changed INSIDE its own run window (the population)."""
    kb.claim_task(conn, tid)
    run_id = kb.get_task(conn, tid).current_run_id
    path.write_text(f"{tid} wrote these bytes\n", encoding="utf-8")
    mtime = os.path.getmtime(path)
    assert kb.complete_task(conn, tid, expected_run_id=run_id, summary=summary)
    # Widen the run window around the write, then model a PRE-SETTLEMENT green.
    conn.execute("UPDATE task_runs SET started_at=?, ended_at=? WHERE id=?",
                 (int(mtime) - 60, int(mtime) + 60, run_id))
    conn.execute("UPDATE tasks SET settlement=NULL, subject_path=NULL, subject_sha256=NULL, "
                 "subject_state=NULL WHERE id=?", (tid,))
    conn.execute("UPDATE task_runs SET settlement=NULL, summary=? WHERE task_id=?", (summary, tid))
    conn.commit()
    return mtime


def _by_class(rows) -> dict:
    return {r["id"]: r for r in rows}


def _settlement(conn, tid):
    return conn.execute("SELECT settlement, subject_path FROM tasks WHERE id=?",
                        (tid,)).fetchone()


def _events(conn, tid, kind=None):
    q = "SELECT kind, payload FROM task_events WHERE task_id=?"
    args: tuple = (tid,)
    if kind:
        q += " AND kind=?"
        args += (kind,)
    return conn.execute(q, args).fetchall()


# --------------------------------------------------------------------------
# 1. the t_97e4a641 contradiction: an ASSERTED row is not ambiguous
# --------------------------------------------------------------------------


def test_an_asserted_repair_row_proves_even_when_its_prose_named_three_cards(
    kanban_home: Path, tree: Path,
) -> None:
    """A repair publish names the card whose bytes it restored — by construction.

    ``t_97e4a641`` published ``work/t_f025246c/probe_eof.sh`` as a restore for
    ``t_5cb75ec5``; the row is ``by_card=t_97e4a641`` with ``by_card_rule=
    asserted`` and ``by_card_ambiguous=True`` (4 tokens). The classifier refused
    it for the flag alone, which is the hole ``tree_edit._exact_card`` already
    closed for the tree's own accounting.
    """
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="restored a sibling's file", assignee="ps5-pm")
        rel = "work/t_deadbeef/probe_eof.sh"
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        _legacy_touched(conn, tid, tree / rel, f"Restored {rel} byte-exact for t_5cb75ec5")
        _ledger_row(
            tree, rel=rel, by_card=tid, by_card_rule="asserted",
            by_card_source="asserted", by_card_assert="work-path",
            by_card_ambiguous=True, by_card_conflict=True,
            by_tokens=["t_5cb75ec5", "t_f025246c", "t_43915251", tid],
            by=f"ps5-pm t_5cb75ec5: restore of {rel} -- published from verify card {tid}",
        )
        decision = {d["id"]: d for d in kb.classify_settlements(
            conn, days=14, roots=[str(tree)], apply=True)}[tid]
        assert decision["action"] == "rewrite"
        assert _settlement(conn, tid)["settlement"] == "landed"
        event = json.loads(_events(conn, tid, "settlement_classified")[0]["payload"])
        assert event["ledger_by_card"] == tid
        assert event["ledger_by_card_source"] == "asserted"


def test_a_first_token_row_whose_prose_named_two_cards_proves_nothing(
    kanban_home: Path, tree: Path,
) -> None:
    """Where the identity DID rest on the prose, 2+ tokens is still no proof."""
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="identity rested on the prose", assignee="ps5-pm")
        other = "t_ffffffff"
        rel = "work/t_cafebabe/mkprobe.py"
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        _legacy_touched(conn, tid, tree / rel, f"Touched {rel}")
        _ledger_row(
            tree, rel=rel, by_card=tid, by_card_rule="first-token",
            by_card_source="first-token", by_card_ambiguous=True,
            by_tokens=[tid, other], by=f"ps5-pm {tid}: restore of {rel} for {other}",
        )
        decision = {d["id"]: d for d in kb.classify_settlements(
            conn, days=14, roots=[str(tree)], apply=True)}[tid]
        assert decision["action"] == "leave"
        assert decision["reason"] == "no_proof"
        assert "by_card_ambiguous" in (decision["refusal"] or "")
        assert _settlement(conn, tid)["settlement"] is None


# --------------------------------------------------------------------------
# 2. a by_card that is not a task id is never proof, and is NAMED
# --------------------------------------------------------------------------


def test_a_bare_profile_by_card_is_never_counted_as_proof(
    kanban_home: Path, tree: Path,
) -> None:
    """``by_card='ps5-pm'`` is a profile, not a card (live row: ``t_cbc9f997``).

    Before the fix the lookup ``by_card[(task_id, rel)]`` simply never matched a
    profile name, so the row read as "no receipt at all" — the failure was
    silent and indistinguishable from a write nobody recorded.
    """
    rel = "harness/door_audit.py"
    (tree / rel).write_text("door audit bytes\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="a receipt that names no card", assignee="ps5-pm")
        mtime = _legacy_touched(conn, tid, tree / rel, f"Edited {rel}")
        _ledger_row(tree, rel=rel, at=mtime, by="ps5-pm", by_card="ps5-pm",
                    by_card_rule="string", by_card_source="string",
                    by_tokens=[], by_card_ambiguous=False)

        rows = _by_class(kb.settlement_attribution(
            conn, days=14, roots=[str(tree)], watch=False))
        row = rows[tid]
        assert row["class"] == kb.ATTRIB_BY_CARD_AMBIGUOUS
        assert "is not a task id" in (row["refusal"] or "")
        assert "'ps5-pm'" in (row["refusal"] or "")

        decisions = {d["id"]: d for d in kb.classify_settlements(
            conn, days=14, roots=[str(tree)], apply=True)}
        assert tid not in decisions or decisions[tid]["action"] == "leave"
        assert _settlement(conn, tid)["settlement"] is None


def test_a_row_whose_by_card_is_a_profile_but_whose_tokens_name_one_card_attributes(
    kanban_home: Path, tree: Path,
) -> None:
    """``by_tokens`` is the other place a card can be named — one token is exact."""
    rel = "harness/live.py"
    (tree / rel).write_text("live bytes\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="tokens carry the card", assignee="ps5-pm")
        _legacy_touched(conn, tid, tree / rel, f"Published {rel}")
        _ledger_row(tree, rel=rel, by="ps5-pm", by_card="ps5-pm",
                    by_card_rule="string", by_tokens=[tid],
                    by_card_ambiguous=False)
        decision = {d["id"]: d for d in kb.classify_settlements(
            conn, days=14, roots=[str(tree)], apply=True)}[tid]
        assert decision["action"] == "rewrite"
        assert _settlement(conn, tid)["settlement"] == "landed"


def test_receipt_proves_refuses_a_profile_name_directly() -> None:
    receipt = {"by_card": "ps5-pm", "by_card_ambiguous": False,
               "path": "/tmp/x", "sha256": "a" * 64}
    assert kb._receipt_proves(receipt, ["/tmp"]) is False


# --------------------------------------------------------------------------
# 3. the ledger is a window: the floor memory keeps what the ring dropped
# --------------------------------------------------------------------------


def test_a_receipt_the_ring_trimmed_is_still_a_receipt(
    kanban_home: Path, tree: Path,
) -> None:
    """The ring holds 400 rows; the door remembers dropped ones by path.

    Ten of the 23 "silent" rows are this: the door published the file, trimmed
    its row, and kept the receipt in ``state/tree_edit.latest.json`` — which
    names the card, the publish time and the sha.
    """
    rel = "tools/waiter_census.py"
    (tree / rel).write_text("census bytes\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="its row was trimmed", assignee="ps5-pm")
        mtime = _legacy_touched(conn, tid, tree / rel, f"Published {rel}")
        _floor_memory(tree, rel=rel, by=f"ps5-pm {tid}",
                      at=mtime, at_text="2026-11-25 05:54:36")

        row = _by_class(kb.settlement_attribution(
            conn, days=14, roots=[str(tree)], watch=False))[tid]
        assert row["class"] == kb.ATTRIB_TRIMMED
        assert (row["floor_receipt"] or {}).get("by_card") == tid

        decision = {d["id"]: d for d in kb.classify_settlements(
            conn, days=14, roots=[str(tree)], apply=True)}[tid]
        assert decision["action"] == "rewrite"
        assert decision["receipt"]["by_card_source"] == "floor-memory"
        assert _settlement(conn, tid)["settlement"] == "landed"


def test_the_floor_memory_does_not_prove_an_older_publish_by_another_card(
    kanban_home: Path, tree: Path,
) -> None:
    """Its one entry per path is the NEWEST publish — not this card's."""
    rel = "work/cut_when_clean.v2.sh"
    (tree / rel).write_text("cut bytes\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="someone else published it since", assignee="ps5-pm")
        mtime = _legacy_touched(conn, tid, tree / rel, f"Published {rel}")
        _floor_memory(tree, rel=rel, by="ps5-pm t_70724f78",
                      at=mtime - 40000, at_text="2026-11-24 06:05:41")
        row = _by_class(kb.settlement_attribution(
            conn, days=14, roots=[str(tree)], watch=False))[tid]
        assert row["class"] != kb.ATTRIB_TRIMMED
        assert row["class"] in (kb.ATTRIB_SILENT, kb.ATTRIB_BY_CARD_AMBIGUOUS)


# --------------------------------------------------------------------------
# 4. the attribution surface: one class per row, and never a write
# --------------------------------------------------------------------------


def test_attribution_splits_the_classes_and_writes_nothing(
    kanban_home: Path, tree: Path,
) -> None:
    (tree / "harness" / "shared.py").write_text("shared\n", encoding="utf-8")
    (tree / "work" / "scratch.md").write_text("scratch\n", encoding="utf-8")
    with kbc.connect() as conn:
        saw = kb.create_task(conn, title="its receipt names it", assignee="ps5-pm")
        rel_saw = "harness/saw.py"
        (tree / rel_saw).write_text("saw\n", encoding="utf-8")
        _legacy_touched(conn, saw, tree / rel_saw, f"Published {rel_saw}")
        _ledger_row(tree, rel=rel_saw, at=os.path.getmtime(tree / rel_saw), by_card=saw,
                    by_card_rule="asserted", by_card_source="asserted", by_tokens=[saw])

        elsewhere = kb.create_task(conn, title="the ledger blames a sibling", assignee="ps5-pm")
        rel_else = "harness/shared.py"
        _legacy_touched(conn, elsewhere, tree / rel_else, f"Published {rel_else}")
        _ledger_row(tree, rel=rel_else, at=os.path.getmtime(tree / rel_else),
                    by_card="t_1111aaaa", by_card_rule="asserted",
                    by_card_source="asserted", by_tokens=["t_1111aaaa"])

        silent = kb.create_task(conn, title="staged a note", assignee="ps5-pm")
        rel_sil = "work/scratch.md"
        _legacy_touched(conn, silent, tree / rel_sil, f"Wrote {rel_sil} in staging")

        rows = _by_class(kb.settlement_attribution(
            conn, days=14, roots=[str(tree)], watch=False))
        assert rows[saw]["class"] == kb.ATTRIB_SAW_IT
        assert rows[elsewhere]["class"] == kb.ATTRIB_ELSEWHERE
        assert rows[elsewhere]["other_card"] == "t_1111aaaa"
        assert rows[elsewhere]["attribution_conflict"] is True
        assert rows[silent]["class"] == kb.ATTRIB_SILENT

        # Nothing was written: a touched file is a lead, not a landing.
        assert _settlement(conn, saw)["settlement"] is None
        assert _settlement(conn, elsewhere)["settlement"] is None
        assert _settlement(conn, silent)["settlement"] is None
        assert _events(conn, saw) == _events(conn, saw)
        assert _events(conn, saw, "settlement_classified") == []
        second = _by_class(kb.settlement_attribution(
            conn, days=14, roots=[str(tree)], watch=False))
        assert {k: v["class"] for k, v in second.items()} == {
            k: v["class"] for k, v in rows.items()}


def test_a_row_whose_subject_did_not_change_during_its_run_is_not_the_population(
    kanban_home: Path, tree: Path,
) -> None:
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="rewritten after it closed", assignee="ps5-pm")
        rel = "harness/after.py"
        (tree / rel).write_text("after\n", encoding="utf-8")
        _legacy_touched(conn, tid, tree / rel, f"Published {rel}")
        conn.execute("UPDATE task_runs SET started_at=started_at-7200, ended_at=ended_at-7200 "
                     "WHERE task_id=?", (tid,))
        conn.commit()
        assert kb.settlement_attribution(conn, days=14, roots=[str(tree)], watch=False) == []
        kept = kb.settlement_attribution(conn, days=14, roots=[str(tree)], watch=False,
                                         include_untouched=True)
        assert [r["id"] for r in kept] == [tid]
        assert kept[0]["during_run"] is False


# --------------------------------------------------------------------------
# 5. what the tree's own watch says an unreceipted write means
# --------------------------------------------------------------------------


def test_a_watched_door_write_with_no_receipt_is_a_door_bypass(
    kanban_home: Path, tree: Path,
) -> None:
    """Watch marks harness/ for WRITES, the ledger is live, no receipt: a defect."""
    rel = "harness/prose_ids.py"
    (tree / rel).write_text("prose\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="wrote a watched tree around the door",
                             assignee="ps5-pm")
        mtime = _legacy_touched(conn, tid, tree / rel, f"Published {rel}")
        # A live ledger whose horizon is BEFORE the write, with no row for this rel.
        (tree / "harness" / "other.py").write_text("other\n", encoding="utf-8")
        _ledger_row(tree, rel="harness/other.py", at=mtime - 3600,
                    by_card="t_2222bbbb", by_card_rule="asserted",
                    by_card_source="asserted", by_tokens=["t_2222bbbb"])
        _watch(tree, beat_at=mtime)
        row = _by_class(kb.settlement_attribution(conn, days=14, roots=[str(tree)]))[tid]
        assert row["path_class"] == kb.PATH_DOOR
        assert row["class"] == kb.ATTRIB_SILENT
        assert row["door_bypass"] is True
        assert _settlement(conn, tid)["settlement"] is None


def test_a_write_older_than_the_ledger_horizon_is_not_a_bypass(
    kanban_home: Path, tree: Path,
) -> None:
    rel = "harness/old.py"
    (tree / rel).write_text("old\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="predates the receipt mechanism", assignee="ps5-pm")
        mtime = _legacy_touched(conn, tid, tree / rel, f"Published {rel}")
        (tree / "harness" / "other.py").write_text("other\n", encoding="utf-8")
        _ledger_row(tree, rel="harness/other.py", at=mtime + 3600,
                    by_card="t_3333cccc", by_card_rule="asserted",
                    by_card_source="asserted", by_tokens=["t_3333cccc"])
        _watch(tree, beat_at=mtime)
        row = _by_class(kb.settlement_attribution(conn, days=14, roots=[str(tree)]))[tid]
        assert row["path_class"] == kb.PATH_PREDATE
        assert row["door_bypass"] is False


def test_a_blind_watch_is_not_evidence_of_a_bypass(
    kanban_home: Path, tree: Path,
) -> None:
    """No beat near the write: the watch cannot testify that nothing was written."""
    rel = "harness/unseen.py"
    (tree / rel).write_text("unseen\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="the watch was not looking", assignee="ps5-pm")
        mtime = _legacy_touched(conn, tid, tree / rel, f"Published {rel}")
        (tree / "harness" / "other.py").write_text("other\n", encoding="utf-8")
        _ledger_row(tree, rel="harness/other.py", at=mtime - 3600,
                    by_card="t_4444dddd", by_card_rule="asserted",
                    by_card_source="asserted", by_tokens=["t_4444dddd"])
        # Beats exist, but hours away from the write.
        _watch(tree, beat_at=mtime - 40000)
        row = _by_class(kb.settlement_attribution(conn, days=14, roots=[str(tree)]))[tid]
        assert row["watch_alive_at_mtime"] is False
        assert row["door_bypass"] is False


def test_a_results_verdict_is_a_tree_path_the_surface_can_see(
    kanban_home: Path, tree: Path,
) -> None:
    """``results/`` and ``notes/`` are published trees: naming one is a subject.

    Two live rows read ``no_subject`` ("named no tree path at all") because the
    token regex omitted the trees the door publishes but the card's own prose
    named (``results/kanban_t_<card>/VERDICT.md``). It is a path, and a live one.
    """
    rel = "results/kanban_t_abc12345/VERDICT.md"
    (tree / rel).parent.mkdir(parents=True, exist_ok=True)
    (tree / rel).write_text("verdict\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="named its verdict", assignee="ps5-pm")
        _legacy_touched(conn, tid, tree / rel, f"Wrote the verdict to {rel}")
        row = _by_class(kb.settlement_attribution(
            conn, days=14, roots=[str(tree)], watch=False))[tid]
        assert row["subject_rel"] == rel
        assert row["class"] == kb.ATTRIB_SILENT
        assert "results/" in row["subject_path"]


def test_a_staging_write_is_an_unwatched_path_not_a_bypass(
    kanban_home: Path, tree: Path,
) -> None:
    rel = "work/staged/manifest.json"
    (tree / rel).parent.mkdir(parents=True, exist_ok=True)
    (tree / rel).write_text("{}\n", encoding="utf-8")
    with kbc.connect() as conn:
        tid = kb.create_task(conn, title="staged a manifest", assignee="ps5-pm")
        mtime = _legacy_touched(conn, tid, tree / rel, f"Wrote {rel} before publishing")
        (tree / "harness" / "other.py").write_text("other\n", encoding="utf-8")
        _ledger_row(tree, rel="harness/other.py", at=mtime - 3600,
                    by_card="t_5555eeee", by_card_rule="asserted",
                    by_card_source="asserted", by_tokens=["t_5555eeee"])
        _watch(tree, beat_at=mtime)
        row = _by_class(kb.settlement_attribution(conn, days=14, roots=[str(tree)]))[tid]
        assert row["path_class"] == kb.PATH_UNWATCHED
        assert row["door_bypass"] is False
