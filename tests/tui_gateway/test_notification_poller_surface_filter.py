"""Completion events that v1 would not surface are dropped in the TUI poller.

The fork held a subagent-owned completion requeued while its child still ran
(``should_hold_completion_event``). That hold belongs to the process_registry completion-hold
trio, which the audit retires (S5); v1's own policy is ``should_surface_notification`` — a child's
raw process completion belongs to its delegation result, not the parent chat. Apply it at
admission so the completion never becomes a parent turn mid-task.
"""

from __future__ import annotations

import contextlib
import queue
import threading
import time
from types import SimpleNamespace

from tui_gateway import session_notifications
from tui_gateway.method_ctx import rebind


def _run_poller(monkeypatch, tmp_path, events_in, should_surface, *, stop_after: float | None = None):
    from terminal_backends import process_registry

    stop = threading.Event()
    events = queue.Queue()
    for event in events_in:
        events.put(event)
    monkeypatch.setattr(process_registry.process_registry, "completion_queue", events)
    delivered: list[dict] = []

    def handle(_sid, _session, ready, *_a, **_kw):
        delivered.extend(ready)
        stop.set()

    poll = rebind(session_notifications._notification_poller_scoped_loop, {
        "time": time, "_LOOP_POLL_SECONDS": 0, "_KANBAN_POLL_SECONDS": 0,
        "should_surface_notification": should_surface,
        "_maybe_fire_tui_loop_tick": lambda *a: None,
        "_maybe_fire_tui_heartbeat_tick": lambda *a: None,
        "_notif_poll_kanban": lambda *a: None,
        "_session_profile_runtime_scope": lambda session: contextlib.nullcontext(),
        "_session_home": lambda session: tmp_path,
        "_notif_handle_ready": handle,
    })
    timer = None
    if stop_after is not None:
        timer = threading.Timer(stop_after, stop.set)
        timer.daemon = True
        timer.start()
    try:
        poll(stop, "live", {"agent": object(), "history_lock": threading.RLock(),
                            "session_key": "chat",
                            "active_session_lease": SimpleNamespace(lease_id="lease", released=False)})
    finally:
        stop.set()
        if timer is not None:
            timer.cancel()
    return delivered


def test_a_child_completion_is_dropped_and_an_owner_completion_is_delivered(monkeypatch, tmp_path):
    child = {"type": "completion", "session_id": "s", "task_id": "sa-1", "owner_task_id": "sa-1"}
    owner = {"type": "completion", "session_id": "s", "task_id": "proc-1"}

    delivered = _run_poller(
        monkeypatch, tmp_path, [child, owner],
        lambda evt: not str(evt.get("task_id") or "").startswith("sa-"),
    )

    assert [event["task_id"] for event in delivered] == ["proc-1"]


def test_a_batch_of_only_child_completions_delivers_nothing(monkeypatch, tmp_path):
    child = {"type": "completion", "session_id": "s", "task_id": "sa-1"}

    delivered = _run_poller(monkeypatch, tmp_path, [child], lambda evt: False, stop_after=0.5)

    assert delivered == []
