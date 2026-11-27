"""Declared retirements: the worker -> orchestrator handoff for retiring a card.

A dispatched worker must not mutate a sibling card
(``tools/kanban_tools.py::_enforce_worker_task_ownership``), and the
``hermes kanban`` CLI refuses board mutations from a fenced descendant
(``hermes_cli/kanban.py::_DELEGATED_CHILD_DENIED_ACTIONS``).  Before this
module a lane worker that PROVED a sibling card was junk (a leaked fixture mint,
a duplicate, a card whose premise a measurement killed) had no sanctioned way to
retire it: every path either refused or required laundering the fence, which
destroys the attribution the fence exists to protect.

Two orchestrator surfaces replace that hole:

``kanban_archive``
    An orchestrator-scope agent call archives immediately.  The ``archived``
    event carries ``actor`` and ``reason``, so the durable record says WHO
    retired the card and WHY.

declared retire list (this module)
    A worker calls ``kanban_retire``; that only *declares* the retirement.  The
    declaration lands in ``retirement-queue.json`` next to the board's
    ``kanban.db``, plus a ``retirement_declared`` event on the declaring card.
    An orchestrator identity applies it later:

    * the dispatcher tick (``kanban_db_dispatch._dispatch_once_locked``), and
    * the cron tick's housekeeping pass (``cron/scheduler_tick.py``) — a fresh
      process per tick, so a landed change applies without restarting the
      gateway that spawns workers.

    The applied ``archived`` event names the applier (``actor``), the reason and
    the declarer (``declared_by``), so the handoff is attributable end to end.

Queue file: one JSON list per board, ``<board dir>/retirement-queue.json``,
derived from the board DB that is actually open (``PRAGMA database_list``), not
from the profile-resolved ``kanban_home()``.  Applied and rejected entries are
appended to ``<queue>.applied.jsonl`` before they leave the queue, so the file
itself is a durable audit trail.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any, Iterable, Optional

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc

QUEUE_NAME = "retirement-queue.json"
DECLARED_EVENT = "retirement_declared"

# Bounds: a declaration is a routing hint, not a bulk-delete tool.
MAX_DECLARATIONS_PER_CALL = 50
MAX_REASON_CHARS = 2000
MAX_ATTEMPTS = 5
QUEUE_APPLY_LIMIT = 200


# ---------------------------------------------------------------------------
# Queue location
# ---------------------------------------------------------------------------

def db_path_of(conn: Any) -> Optional[Path]:
    """The file the connection is actually reading/writing (``PRAGMA database_list``)."""
    try:
        for row in conn.execute("PRAGMA database_list"):
            # (seq, name, file) — ``main`` is the board.
            if str(row[1]) == "main" and row[2]:
                return Path(str(row[2]))
    except Exception:
        return None
    return None


def queue_path_for_db(db_path: os.PathLike[str] | str) -> Path:
    """``<board dir>/retirement-queue.json`` — beside the board's own ``kanban.db``."""
    return Path(db_path).expanduser().resolve().parent / QUEUE_NAME


def queue_path(conn: Any) -> Optional[Path]:
    db_path = db_path_of(conn)
    return queue_path_for_db(db_path) if db_path is not None else None


def _lock_path(queue: Path) -> Path:
    return queue.with_suffix(".lock")


@contextlib.contextmanager
def _queue_lock(queue: Path):
    """Serialise read-modify-write of one board's queue across processes.

    The dispatcher and the cron ticker can both apply a queue; without the lock
    the same declaration could be archived twice *and* one rewrite could drop the
    other's entries.  ``flock`` is advisory but every writer here takes it.
    """
    queue.parent.mkdir(parents=True, exist_ok=True)
    try:
        import fcntl
    except ImportError:  # pragma: no cover - Windows: single-writer in practice
        yield
        return
    with open(_lock_path(queue), "a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


# ---------------------------------------------------------------------------
# Reading and writing the declarations
# ---------------------------------------------------------------------------

def read_queue(queue: Path) -> list[dict[str, Any]]:
    """Parse the queue; a damaged file is treated as empty (never blocks a tick)."""
    try:
        raw = json.loads(queue.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        raw = raw.get("declarations")
    if not isinstance(raw, list):
        return []
    return [entry for entry in raw if isinstance(entry, dict) and entry.get("task_id")]


def _write_queue(queue: Path, entries: Iterable[dict[str, Any]]) -> None:
    queue.parent.mkdir(parents=True, exist_ok=True)
    tmp = queue.with_name(queue.name + f".tmp.{os.getpid()}")
    tmp.write_text(json.dumps(list(entries), indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, queue)


def _append_audit(queue: Path, records: Iterable[dict[str, Any]]) -> None:
    """Append applied/rejected outcomes to ``<queue>.applied.jsonl`` (best effort)."""
    records = list(records)
    if not records:
        return
    try:
        with open(queue.with_name(queue.name + ".applied.jsonl"), "a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(record, sort_keys=True) + "\n" for record in records)
    except OSError:
        pass


def declare_retirements(
    conn: Any,
    task_ids: Iterable[str],
    *,
    reason: str,
    requested_by: str,
    source_card: Optional[str] = None,
) -> dict[str, Any]:
    """Declare *task_ids* for retirement on the board *conn* belongs to.

    Idempotent: the same ``(task_id, source_card)`` pair is never queued twice.
    Returns the queued ids and the ids that were already declared by this card.
    """
    ids = [str(tid).strip() for tid in task_ids if str(tid).strip()]
    if not ids:
        raise ValueError("at least one task id is required")
    if len(ids) > MAX_DECLARATIONS_PER_CALL:
        raise ValueError(
            f"at most {MAX_DECLARATIONS_PER_CALL} retirements per call, got {len(ids)}")
    reason = (reason or "").strip()
    if not reason:
        raise ValueError("reason is required: a retirement must say why the card is junk")
    if len(reason) > MAX_REASON_CHARS:
        reason = reason[:MAX_REASON_CHARS].rstrip()

    queue = queue_path(conn)
    if queue is None:
        raise ValueError("cannot resolve the board file for this connection")

    now = int(time.time())
    queued: list[str] = []
    duplicate: list[str] = []
    with _queue_lock(queue):
        entries = read_queue(queue)
        known = {(str(e.get("task_id")), str(e.get("source_card") or "")) for e in entries}
        for tid in dict.fromkeys(ids):  # order-preserving dedupe
            key = (tid, str(source_card or ""))
            if key in known:
                duplicate.append(tid)
                continue
            entries.append({
                "task_id": tid,
                "reason": reason,
                "requested_by": requested_by,
                "source_card": source_card,
                "declared_at": now,
                "attempts": 0,
            })
            known.add(key)
            queued.append(tid)
        if queued:
            _write_queue(queue, entries)
    return {"queue": str(queue), "queued": queued, "already_declared": duplicate}


def record_declaration(conn: Any, card_id: str, *, task_ids: list[str], reason: str,
                       queue: Optional[Path] = None) -> None:
    """Append a ``retirement_declared`` event to the declaring card.

    The declaration must be visible in the *card's* history, not only in a file:
    whoever audits that card later needs to see what it asked for and why.
    """
    payload = {
        "task_ids": list(task_ids),
        "reason": reason,
        "queue": str(queue) if queue else None,
    }
    with kb.write_txn(conn):
        kb._append_event(conn, card_id, DECLARED_EVENT, payload)


# ---------------------------------------------------------------------------
# Applying the declarations (orchestrator identity only)
# ---------------------------------------------------------------------------

def apply_declared_retirements(
    conn: Any,
    *,
    actor: str,
    limit: int = QUEUE_APPLY_LIMIT,
) -> list[dict[str, Any]]:
    """Archive every declared task this board still has, returning the outcomes.

    *actor* names the orchestrator doing the work (``dispatcher``, ``cron-tick``);
    it lands in each ``archived`` event next to ``reason`` and ``declared_by``.
    A missing queue file is a no-op (one ``stat`` per tick).
    """
    queue = queue_path(conn)
    if queue is None or not queue.exists():
        return []

    outcomes: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []
    with _queue_lock(queue):
        entries = read_queue(queue)
        if not entries:
            return []
        for index, entry in enumerate(entries):
            if len(outcomes) >= max(1, limit):
                remaining.extend(entries[index:])
                break
            tid = str(entry.get("task_id") or "").strip()
            reason = str(entry.get("reason") or "").strip() or "declared retirement"
            declared_by = str(entry.get("requested_by") or "").strip() or None
            outcome: dict[str, Any] = {
                "task_id": tid,
                "reason": reason,
                "declared_by": declared_by,
                "source_card": entry.get("source_card"),
                "actor": actor,
                "at": int(time.time()),
            }
            task = kb.get_task(conn, tid) if tid else None
            if task is None:
                outcome["outcome"] = "unknown_task"
                outcomes.append(outcome)
                continue
            if task.status == "archived":
                outcome["outcome"] = "already_archived"
                outcomes.append(outcome)
                continue
            if str(task.status) == "running":
                # A declaration must never kill a live worker. It stands until the
                # card stops running (``archive_task`` would terminate the worker
                # and close its run), so the entry stays queued.
                outcome["outcome"] = "deferred_running"
                outcomes.append(outcome)
                remaining.append(entry)
                continue
            try:
                ok = kb.archive_task(conn, tid, reason=reason, actor=actor,
                                     declared_by=declared_by)
            except Exception as exc:  # keep the declaration for a later tick
                entry["attempts"] = int(entry.get("attempts") or 0) + 1
                entry["last_error"] = f"{type(exc).__name__}: {exc}"[:400]
                outcome["outcome"] = "error"
                outcome["error"] = entry["last_error"]
                outcomes.append(outcome)
                if entry["attempts"] < MAX_ATTEMPTS:
                    remaining.append(entry)
                continue
            outcome["outcome"] = "archived" if ok else "not_archived"
            outcomes.append(outcome)
        _write_queue(queue, remaining)
    _append_audit(queue, outcomes)
    return outcomes


def board_dbs_for_apply(home: Optional[Path] = None) -> list[Path]:
    """Every board DB on this Kanban home that has a pending declaration.

    The cron ticker runs in the *default* home but the lanes live on named
    boards, so enumeration cannot go through the routing resolver (which answers
    with the caller's pinned board).  ``board_db_path`` semantics, by hand.
    """
    root = Path(home) if home is not None else kb.kanban_home()
    candidates: list[Path] = [root / "kanban.db"]
    boards_root = root / "kanban" / "boards"
    if boards_root.is_dir():
        candidates.extend(sorted(boards_root.glob("*/kanban.db")))
    return [db for db in candidates
            if db.is_file() and db.with_name(QUEUE_NAME).is_file()]


def apply_all_boards(*, actor: str, home: Optional[Path] = None) -> list[dict[str, Any]]:
    """Apply every board's declarations; the cron tick's entry point.

    Touches no board that has no queue file, so a tick with nothing declared
    costs one ``stat`` per board.
    """
    applied: list[dict[str, Any]] = []
    for db_path in board_dbs_for_apply(home):
        try:
            conn = kbc.connect(db_path=db_path)
        except Exception:
            continue
        try:
            for outcome in apply_declared_retirements(conn, actor=actor):
                applied.append({**outcome, "board_db": str(db_path)})
        except Exception:
            continue
        finally:
            with contextlib.suppress(Exception):
                conn.close()
    return applied
