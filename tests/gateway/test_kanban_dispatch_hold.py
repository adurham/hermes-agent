"""Dispatch hold: a restart or external drain must stop NEW kanban spawns while
in-flight workers finish, or the dispatcher refills every freed slot and the
idle wait never converges (observed: a 40-minute restart wait that never ended).

The hold flag lives on the gateway runner as ``_dispatch_hold``; these tests set
it directly — that attribute is the contract the restart/drain setters drive
(``restart_when_idle.request_restart`` and the external-drain enter/exit hooks).
"""
import asyncio
import logging
from types import SimpleNamespace

from gateway import kanban_watchers as kw
from gateway.kanban_watchers_dispatcher import _DispatcherSettings, _KanbanDispatcher


def _settings(max_spawn=None) -> _DispatcherSettings:
    return _DispatcherSettings(
        interval=60.0,
        max_spawn=max_spawn,
        max_in_progress=24,
        failure_limit=2,
        stale_timeout_seconds=0,
        reconcile_orphans=True,
        default_assignee=None,
        max_in_progress_per_profile=12,
    )


def _dispatcher(settings=None) -> _KanbanDispatcher:
    return _KanbanDispatcher(SimpleNamespace(), settings or _settings())


def test_hold_caps_spawns_without_dropping_the_tick():
    kwargs = _dispatcher().tick_kwargs(hold=True)
    # 0 is a live concurrency cap in dispatch_once: running_count >= 0 always holds,
    # so bookkeeping (reaping, stale timeouts, reclaims) still runs but nothing spawns.
    assert kwargs["max_spawn"] == 0
    assert kwargs["max_in_progress"] == 24


def test_no_hold_keeps_the_configured_cap():
    settings = _settings(max_spawn=8)
    kwargs = _dispatcher(settings).tick_kwargs(hold=False)
    assert kwargs["max_spawn"] == 8


def test_tick_once_passes_the_hold_to_every_board():
    d = _dispatcher()
    seen = []

    def fake_tick(slug, hold=False):
        seen.append((slug, hold))
        return "result"

    d._board_slugs = lambda: ["ps5-hv", "shark"]
    d.tick_once_for_board = fake_tick

    assert d.tick_once(True) == [("ps5-hv", "result"), ("shark", "result")]
    assert seen == [("ps5-hv", True), ("shark", True)]


def test_watcher_reads_the_runner_hold_and_logs_it_once_per_engagement(monkeypatch, caplog):
    """Drives the real watcher loop: the runner attribute is the whole contract."""
    from gateway.run import GatewayRunner

    seen = []

    class _RecordingDispatcher(kw._KanbanDispatcher):
        def refresh_caps(self, load_config):
            pass

        def auto_decompose_tick(self, auto_decompose_per_tick):
            return 0

        def ready_nonempty(self):
            return False

        def tick_once(self, hold=False):
            seen.append(bool(hold))
            if len(seen) == 2:
                runner._dispatch_hold = None  # drain released mid-loop
            elif len(seen) == 3:
                runner._dispatch_hold = {"reason": "external drain"}  # re-engaged
            elif len(seen) >= 4:
                runner._running = False
            return []

    monkeypatch.setattr(kw, "_KanbanDispatcher", _RecordingDispatcher)
    monkeypatch.setattr(kw, "_resolve_dispatcher_settings", lambda _cfg, _kb: _settings())
    monkeypatch.setattr(kw, "_kanban_dispatch_allowed", lambda: True)
    monkeypatch.setattr(kw, "_resolve_auto_decompose_settings", lambda _lc: (False, 3))
    monkeypatch.setattr(kw, "_log_spawn_results", lambda _results: True)
    real_sleep = asyncio.sleep
    monkeypatch.setattr(kw.asyncio, "sleep", lambda _s: real_sleep(0))

    runner = GatewayRunner.__new__(GatewayRunner)
    runner._running = True
    runner._dispatch_hold = {"reason": "restart requested"}
    runner._kanban_dispatcher_boot = lambda: (dict, SimpleNamespace(), {})
    runner._release_kanban_dispatcher_lock = lambda: None

    guard = [0]

    async def _no_wait(interval):
        guard[0] += 1
        if guard[0] > 50:  # a broken loop must fail the test, not spin forever
            runner._running = False

    runner._sleep_between_ticks = _no_wait
    caplog.set_level(logging.INFO, logger=kw.logger.name)

    asyncio.run(runner._kanban_dispatcher_watcher())

    # Held from the first tick; released; re-held. The tick itself never stops.
    assert seen == [True, True, False, True]
    held_lines = [
        r.getMessage() for r in caplog.records
        if "dispatch held" in r.getMessage()
    ]
    assert held_lines == [
        "kanban dispatcher: dispatch held (restart requested) — no new workers until "
        "the wait ends; running workers finish normally",
        "kanban dispatcher: dispatch held (external drain) — no new workers until "
        "the wait ends; running workers finish normally",
    ]
