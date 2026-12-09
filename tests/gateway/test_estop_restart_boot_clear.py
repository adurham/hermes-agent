"""A sentinel a RESTART wrote must not outlive the restart: the boot that completes it lifts it.

The measured defect: ``hermes_safe_restart.sh`` wrote a profile ``ESTOP``, ran the restart, and
was SIGKILLed 5 s after the boot — it lived inside the unit's own cgroup, so its ``trap cleanup
EXIT`` never ran and the ``hermes resume`` half never happened. The sentinel then stood ~40 min
past the restart it belonged to, freezing cron dispatch, six clocks, a deploy gate and 13 kanban
admissions.

The clear must be seated ONLY on the boot (after the pid-file claim), never on GatewayRunner
construction — the test suite and the desktop build runners too. The restart-token sentinel
family itself (``agent/estop.clear_completed_restart``) is S1/S6's half of this package; these
arms pin the S5 seat, its wiring and its degradation.
"""
from __future__ import annotations

import inspect


def test_the_boot_seat_forwards_the_boot_clock_and_returns_the_cleared_records(monkeypatch, caplog):
    import logging

    from agent import estop
    from gateway.run_runtime_init import boot_lift_restart_estop

    seen = {}
    record = {"restart_token": "safe-restart/1/2", "engaged_at": "2026-12-05T10:38:00+00:00",
              "reason": "safe restart of hermes-gateway", "path": "/h/ESTOP"}

    def clear(*, boot_started_at=None):
        seen["boot_started_at"] = boot_started_at
        return [record]

    monkeypatch.setattr(estop, "clear_completed_restart", clear, raising=False)
    caplog.set_level(logging.WARNING, logger="gateway.run")

    assert boot_lift_restart_estop(boot_started_at=123.5) == [record]
    assert seen["boot_started_at"] == 123.5
    assert "lifted the ESTOP a restart wrote" in caplog.text
    assert "safe-restart/1/2" in caplog.text


def test_the_boot_seat_is_a_no_op_without_the_restart_token_family(monkeypatch):
    """Degradation: until S1/S6's estop half lands, the seat must not crash the boot."""
    from agent import estop
    from gateway.run_runtime_init import boot_lift_restart_estop

    monkeypatch.delattr(estop, "clear_completed_restart", raising=False)
    assert boot_lift_restart_estop(boot_started_at=1.0) == []


def test_a_failing_clear_never_aborts_the_boot(monkeypatch, caplog):
    import logging

    from agent import estop
    from gateway.run_runtime_init import boot_lift_restart_estop

    def boom(*, boot_started_at=None):
        raise OSError("read-only home")

    monkeypatch.setattr(estop, "clear_completed_restart", boom, raising=False)
    caplog.set_level(logging.WARNING, logger="gateway.run")
    assert boot_lift_restart_estop(boot_started_at=1.0) == []
    assert "could not lift a restart's ESTOP sentinel" in caplog.text


def test_the_clear_is_seated_on_the_boot_after_the_pid_claim():
    """Wiring pin: the clear must sit in the boot runtime AFTER the pid-file claim, not before."""
    from gateway import run_bootstrap

    src = inspect.getsource(run_bootstrap._start_gateway_runtime)
    claim = src.index("_start_gateway_claim_pid_file")
    seat = src.index("boot_lift_restart_estop(boot_started_at=_boot_started_at)")
    assert claim < seat, "the clear runs before this process is proven to own the gateway"
    assert src.index("_boot_started_at = time.time()") < claim
