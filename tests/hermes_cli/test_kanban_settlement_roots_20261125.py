"""Settlement tests, part 2: a tree-relative subject is not an absent one.

t_dc72161c: every green in a 14-day window read ``deferred/subject_absent``
because completion resolved the handoff's relative subject against the card's
scratch workspace (which holds no tree). These tests pin the repair:

* a relative subject resolves against the DECLARED lane roots — the profile's
  ``kanban.settlement_roots``, the board's ``settlement_roots``/``default_workdir``,
  or ``$KANBAN_LANE_ROOT`` — and is recorded as the ABSOLUTE path it resolved to;
* a spelling that resolves under several roots with different bytes fails CLOSED
  (``deferred/subject_ambiguous``) unless the handoff's own sha picks one.

The reader half (``unsettled`` never echoing a stale state, ``reconcile``) is
part of the fork's audit CLI, which is deliberately NOT ported — see
NOTES-S4.md — so only the write-path tests live here.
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
