"""The loss record can name the signal that killed a managed worker child.

A loss used to say only ``EOFError``: the child's wait status — SIGKILL vs exit 0 vs our own
SIGTERM — was held by the owner at that instant and thrown away, which is why 81 losses in one
day (2026-11-25) could not be told apart, and four restart-time deaths were misdiagnosed as an
OOM kill. ``loss_state`` now reads the status (and whether our own teardown closed the child)
before the reap, and ``_record_lost_attempt`` passes it — with the owner's restart/drain flags
and the worker's cgroup memory, captured before the status read — to ``record_worker_loss``.

The fork's other half of this file (``close()`` latching a Stop so its own teardown does not read
as a lost pipe) belongs to the RETIRE unit and is not ported; ``owner_closed`` carries that fact
into the evidence instead.
"""
import asyncio
import subprocess
import sys
from types import SimpleNamespace

import pytest

# Says nothing and never exits on its own: the reader parks on the pipe.
QUIET = "import time\ntime.sleep(300)\n"
# Exits at once without a word: the reader gets a real EOF from a child nobody closed.
EXITS = "import sys\nsys.exit(0)\n"


def _spawn(script):
    return subprocess.Popen([sys.executable, '-c', script], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


@pytest.mark.platforms("linux")
def test_the_loss_state_names_the_signal_that_killed_the_child():
    from gateway.session_managed_worker import ManagedWorker
    child = _spawn(QUIET)
    worker = ManagedWorker(child)
    try:
        child.kill()  # SIGKILL: the census the board needs to be able to read
        assert worker.loss_state() == {'exit_status': -9, 'owner_closed': False}
        assert child.returncode == -9
    finally:
        worker.close()


@pytest.mark.platforms("linux")
def test_the_loss_state_reports_our_own_close():
    from gateway.session_managed_worker import ManagedWorker
    child = _spawn(QUIET)
    worker = ManagedWorker(child)
    worker.close()  # SIGTERM, and the latch must say it was ours
    assert worker.loss_state() == {'exit_status': -15, 'owner_closed': True}


@pytest.mark.platforms("linux")
def test_the_loss_state_reports_a_clean_exit_as_zero():
    from gateway.session_managed_worker import ManagedWorker
    child = _spawn(EXITS)
    worker = ManagedWorker(child)
    try:
        assert worker.loss_state(wait=10) == {'exit_status': 0, 'owner_closed': False}
    finally:
        worker.close()


@pytest.mark.platforms("linux")
def test_the_loss_state_reports_a_child_that_outlives_the_wait_as_running():
    """Never wait past the bound: a child still running is recorded as ``None``, not blocked on."""
    from gateway.session_managed_worker import ManagedWorker
    child = _spawn(QUIET)
    worker = ManagedWorker(child)
    try:
        assert worker.loss_state(wait=0.05) == {'exit_status': None, 'owner_closed': False}
    finally:
        worker.close()


@pytest.mark.asyncio
@pytest.mark.platforms("linux")
async def test_a_loss_records_the_exit_status_owner_state_and_cgroup_memory(monkeypatch):
    """The unit's payload: everything the owner holds at the instant of loss reaches the board."""
    from gateway import session_kanban
    from gateway.session_managed_worker import _record_lost_attempt

    calls = []
    monkeypatch.setattr(session_kanban, '_loss_memory', lambda pid: {'rss_kb': 123, 'pids': 1}, raising=False)

    def record(policy, reason, *, pid=None, bound=False, owner=None, memory=None,
               exit_status=None, owner_closed=None):
        calls.append(dict(reason=reason, pid=pid, bound=bound, owner=owner, memory=memory,
                          exit_status=exit_status, owner_closed=owner_closed))
    monkeypatch.setattr(session_kanban, 'record_worker_loss', record)

    worker = SimpleNamespace(loss_state=lambda: {'exit_status': -9, 'owner_closed': False})
    authority = SimpleNamespace(_restart_requested=True, _draining=True, _external_drain_active=False)
    policy = SimpleNamespace(kanban_json='{"task_id": "t", "run_id": 1}')
    recording = _record_lost_attempt(authority, policy, RuntimeError(), 'EOFError', {'pid': 4242}, worker)
    assert recording is not None
    await recording

    assert calls == [dict(reason='EOFError', pid=4242, bound=True,
                          owner={'restart_requested': True, 'draining': True},
                          memory={'rss_kb': 123, 'pids': 1},
                          exit_status=-9, owner_closed=False)]


@pytest.mark.asyncio
async def test_a_stop_or_superseded_generation_is_not_a_loss(monkeypatch):
    from gateway.session_managed_worker import _record_lost_attempt

    calls = []
    monkeypatch.setattr('gateway.session_kanban.record_worker_loss',
                        lambda *a, **k: calls.append((a, k)))
    authority = SimpleNamespace()
    policy = SimpleNamespace(kanban_json='{"task_id": "t", "run_id": 1}')
    for reason in ('managed_worker_stopped', 'stale_generation'):
        assert _record_lost_attempt(authority, policy, RuntimeError(), reason, None) is None
    assert _record_lost_attempt(authority, policy, asyncio.CancelledError(), 'cancelled', None) is None
    assert calls == []


@pytest.mark.asyncio
async def test_a_loss_without_kanban_context_records_nothing(monkeypatch):
    from gateway.session_managed_worker import _record_lost_attempt

    calls = []
    monkeypatch.setattr('gateway.session_kanban.record_worker_loss', lambda *a, **k: calls.append((a, k)))
    assert _record_lost_attempt(SimpleNamespace(), SimpleNamespace(kanban_json=None),
                                RuntimeError(), 'EOFError', None) is None
    assert calls == []
