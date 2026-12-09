"""Dispatch hold: a restart request must stop NEW kanban spawns while in-flight workers finish.

Without the hold the dispatcher refills every freed slot, so the restart's idle wait never
converges (observed 2026-11-23: a 40-minute wait that never ended). This file pins the S5-owned
setters — the `_dispatch_hold` latch on request_restart and its fields on the runner. The
dispatcher's consumer (`tick_kwargs(hold=...)`) is S4's half of the same package.
"""
from types import SimpleNamespace

import pytest


@pytest.mark.asyncio
async def test_restart_request_engages_the_hold():
    from gateway import restart_when_idle

    runner = SimpleNamespace(
        _restart_task_started=False,
        _restart_requested=False,
        _restart_detached=False,
        _restart_via_service=False,
        _restart_force_event=None,
        _restart_task=None,
    )
    try:
        assert restart_when_idle.request_restart(runner, detached=False, via_service=False) is True
        assert runner._dispatch_hold["reason"] == "restart requested"
        assert isinstance(runner._dispatch_hold["since"], float)
    finally:
        task = getattr(runner, "_restart_task", None)
        if task is not None:
            task.cancel()


@pytest.mark.asyncio
async def test_a_service_restart_also_engages_the_hold():
    from gateway import restart_when_idle

    runner = SimpleNamespace(
        _restart_task_started=False,
        _restart_requested=False,
        _restart_detached=False,
        _restart_via_service=False,
        _restart_force_event=None,
        _restart_task=None,
    )
    try:
        assert restart_when_idle.request_service_restart(runner) is True
        assert runner._dispatch_hold["reason"] == "restart requested"
    finally:
        task = getattr(runner, "_restart_task", None)
        if task is not None:
            task.cancel()


@pytest.mark.asyncio
async def test_cancelling_an_update_pause_releases_the_hold():
    """A cancelled pause leaves the gateway serving: a hold left behind would stop all dispatch."""
    from gateway import restart_when_idle

    runner = SimpleNamespace(
        _restart_task_started=False,
        _restart_requested=False,
        _restart_detached=False,
        _restart_via_service=False,
        _restart_force_event=None,
        _restart_task=None,
        _scale_to_zero_status=lambda *a, **k: None,
        _serving_state=lambda: "running",
    )
    assert restart_when_idle.request_service_restart(runner) is True
    assert runner._dispatch_hold is not None
    assert restart_when_idle.cancel_update_pause(runner) == {"cancelled": True, "plan_restored": False}
    assert runner._dispatch_hold is None


def test_the_runner_initializes_the_hold_fields():
    """The lifecycle init clears both: a stale hold from a previous plan never survives."""
    import inspect

    from gateway.run_runtime_init import GatewayRuntimeInitMixin

    source = inspect.getsource(GatewayRuntimeInitMixin._init_lifecycle_state)
    assert "self._dispatch_hold: Optional[dict] = None" in source
    assert "self._dispatch_hold_logged = False" in source
