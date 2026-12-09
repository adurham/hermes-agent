"""Dashboard loop-stall reporter + GC tuning (CF-1).

The dashboard backend is the process that drops Desktop WebSockets when its loop stalls: 555
"event loop stalled" lines in the owner's gui.log, most naming a gen2 collection in flight. The
reporter keeps the long-standing warning wording (ops greps key on it) but adds the collection
attribution and a mid-stall faulthandler stack dump; the GC tune freezes the startup heap and
raises the thresholds so a full collection is rare.
"""

from __future__ import annotations

import asyncio
import gc
import logging

from hermes_cli import web_server


def test_gc_tuning_raises_the_thresholds_once(monkeypatch):
    old = gc.get_threshold()
    monkeypatch.setattr(web_server, "_GC_TUNED", False)
    try:
        web_server._tune_gc_for_long_lived_process()
        assert gc.get_threshold() == (5_000, 20, 20)
        # Idempotent: a second call must not re-run collect/freeze (the guard is the tell).
        web_server._GC_TUNED = True
        web_server._tune_gc_for_long_lived_process()
        assert gc.get_threshold() == (5_000, 20, 20)
    finally:
        gc.set_threshold(*old)


def test_reporter_logs_a_stall_and_arms_a_stack_dump(tmp_path):
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    logger = logging.getLogger("tests.web_server.loop_stall")
    handler = _Capture()
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    stack_file = tmp_path / "loop_stall_stacks.log"

    async def _run():
        web_server._install_loop_stall_reporter(
            asyncio.get_running_loop(),
            interval_s=0.02,
            stall_threshold_s=0.0,
            stack_dump_after_s=0.05,
            dump_path=str(stack_file),
            log=logger,
        )
        await asyncio.sleep(0.2)

    try:
        asyncio.run(_run())
    finally:
        logger.removeHandler(handler)

    stalls = [record.getMessage() for record in records if "event loop stalled" in record.getMessage()]
    assert stalls, "a zero threshold must report every tick"
    assert any("attribution=gc " in line for line in stalls)
    assert "GIL pressure suspected" in stalls[0]
    assert stack_file.exists()
    assert any("loop watchdog armed" in record.getMessage() for record in records)
