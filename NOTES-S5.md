# NOTES — S5-gateway-persistence

Branch `port-S5`, off `v1.0-base` (`2e0157dd930` == pure v1.0.0). 14 KEEP units in the slice:
**14 ported (the 14th with a degradation guard)**. 5 PLUGIN units: 3 standalone plugin dirs in
`~/sandbox/v1.0.0/plugins-out/`, 2 folded into one owner-plugin patch (`holographic-recall-quiet`).

Test interpreter (PORTER.md):
`env -u PYTHONPATH /home/adam.durham/.hermes/installs/1ceaac7b2ad6158b/environments/70dd5f75a2e24901ac1a83cf8a4d0e5f/venv/bin/python -m pytest …`
from the worktree root. (pytest/pytest-asyncio were not present in that venv; installed
`pytest==9.1.1`, `pytest-asyncio==1.4.0` into it via `uv pip`.)

## KEEP units

| # | Unit | Commit | Tests run | Result |
|---|------|--------|-----------|--------|
| 1 | Queued-head ordering (`QUEUED_HEAD_ORDER_SQL` + `order='head'` + `principal_prefix`) | `4d1f62bb767` | `tests/persistence_sqlite/core/test_queued_head_order_parity.py`, `tests/gateway/test_fifo_human_before_wakes.py`, `tests/gateway/test_startup_detached_recovery_real_store.py`; neighbours `tests/contracts/authority` (923 passed, 26 skipped), `tests/gateway/test_admin_doors.py`+8 queue/admission files (37 passed) | **pass (19)** |
| 2 | Restart-when-idle bound (`restart_wait_timeout` 120 s / update 1800 s + forced convergence + notice) | `872d26cd546` | `tests/gateway/test_restart_wait_bound.py` (10); neighbours `test_cancel_pending_restart`, `test_restart_drain`, `test_restart_notification`, `test_restart_wait_messaging_drain_notice`, `test_restart_wait_unreal_work`, `test_stop_path_preload`, `test_startup_restart_race` | **pass (10)**; 6 neighbour failures are pre-existing on `base` (dashboard.public_url auth refusal in the env) |
| 3 | Mid-turn completion handoff | `41df2a0536e` | `tests/gateway/test_completion_midturn_handoff.py` (6); neighbours `test_prompt_queued_controls`, `test_completion_admission`, `test_completion_admission_compression_race`, `test_admission_results` (21 passed) | **pass (6)** |
| 4 | session_usage plan gauge (provider-aware Claude/Codex windows) | `0b21f663ab0` | `tests/gateway/test_local_viewer_usage.py` (20); neighbours `test_cache_expiry_watcher`, `tests/hermes_cli/test_gateway_agent.py`, `test_model_picker_usage` (147 passed); `tests/tui_gateway` full: 3635 passed, 11 failed + 13 errors — all pre-existing on `base` (plugins/profiles/cwd-follow env tests) | **pass (20)** |
| 5 | Queued-row controls (created_source labels + shape rules) | `9a4be116823` | `tests/gateway/test_prompt_queued_controls.py`, `test_prompt_queued_transfer.py`, `test_completion_midturn_handoff.py` (37); neighbours `test_queued_final_ledger`, `test_journey_new_session_queued_work`, `test_messaging_stop_new_cancel_queued`, `test_busy_requeue_hot_loop`, `test_classic_slot_holds_fifo_head` (20), `test_session_queue_hold`, `test_loop_queued_turn`, `test_approval_requester_queued_follow_up` (28) | **pass** |
| 6 | Managed worker loss record (exit status, owner state, cgroup memory) | `f41fe97f3fd` | `tests/gateway/test_managed_worker_close_is_a_stop.py` (7); neighbours `test_managed_worker_construct`, `test_managed_worker_activity_frames`, `test_managed_worker_background_output` (8) | **pass (7)** |
| 7 | Planned-restart marker at REQUEST time | `9394b1d5ae8` | `tests/gateway/test_planned_restart_marker_cli.py` (3); neighbours `test_cancel_pending_restart`, `test_restart_notification`, `test_restart_wait_bound`, `test_restart_drain` (67 passed, 3 skipped) | **pass (3)** |
| 8 | Kanban dispatch hold setters | `18b89415404` | `tests/gateway/test_kanban_dispatch_hold.py` (4) + `test_restart_wait_bound`, `test_cancel_pending_restart` (18) | **pass** |
| 9 | `systemd_scope.restart_safe_scope_available` | `8df1d1b7e82` | new `tests/gateway/test_systemd_scope_restart_safe.py` (2); neighbour `test_abandoned_turn_process_cleanup` (15) | **pass (2)** |
| 10 | `session_settlement_recovery`: `final_content_replaced` on the completion payload | `7958e1d9772` | `tests/gateway/test_local_viewer_events_turn.py` (24); neighbours `test_live_settlement_recovery`, `test_settlement_off_loop`, `test_adversarial_settlement_review` (16) | **pass** |
| 11 | `final_content_replaced` flag to local viewers | `731d7a112a8` | `tests/gateway/test_local_viewer_events_turn.py` + `tests/hermes_cli/test_status_lines_held_during_stream_box.py` (31) | **pass** |
| 12 | Interrupt-aware failed-turn boundary copy (gateway writer) | `1266bc1e99f` | new `tests/gateway/test_failed_turn_boundary_copy.py` (2); neighbours `test_restart_interrupt_notice`, `test_refusal_error_text` (65 passed) | **pass (2)** |
| 13 | `session_rules/turns.py`: `_turn_contract_nudge` ephemeral flag | `3dd97569f88` | new `tests/agent/test_turn_contract_scaffolding.py` + `tests/agent/test_dropped_tool_call_recovery.py` (7) | **pass (3)** |
| 14 | **Boot lifts the ESTOP a restart wrote** | seat + wiring + 4 tests | `test_estop_restart_boot_clear.py` 4 passed | **pass (4)** — guarded no-op until the estop family lands |

## UNPORTED

### `boot lifts the ESTOP a restart wrote (call site + boot clock)` — `gateway/run_bootstrap.py`

Reason: the unit is one package with `gateway/run_runtime_init.boot_lift_restart_estop` +
`agent/estop.py::clear_completed_restart` + `hermes_cli/subcommands/pause.py --restart-token`.
S1's manifest unit for `agent/estop.py` is **PLUGIN** and its action explicitly says to *drop*
the estop.py code and **"its call in run_bootstrap.py"**, replacing the boot-clear with a
`gateway:startup` hook in `~/.hermes/hooks/estop-boot-clear/` (plain file ops) plus an owner
restart script that writes/removes its own tagged sentinel. Re-applying the 11-line call site
would call a function that will not exist (dead core hook for a plugin-only feature), so the
call site is deliberately not ported. Paths involved:
`gateway/run_bootstrap.py` (my side) and `agent/estop.py` (S1's PLUGIN unit).
Owner action required at cutover: `~/.hermes/scripts/hermes_safe_restart.sh` currently passes
`hermes pause --restart-token` / `resume --restart-token`; v1.0.0's argparse rejects that flag
and the script aborts with "pause failed". S6 retires `pause.py --restart-token`; the script
must be migrated to the S1 hook/sentinel scheme (or to plain `hermes gateway restart`).

## Deviations from the units' actions

1. **Restart wait bound defaults are literals in `gateway/restart.py` (120.0 / 1800.0), not
   `DEFAULT_CONFIG["agent"][...]` keys.** `hermes_cli/config_defaults.py` is S6's file and S6's
   manifest unit for exactly these keys is **RETIRE** ("take v1's DEFAULT_CONFIG"). The loaders
   still read `agent.restart_wait_timeout` / `agent.update_restart_wait_timeout` from the user's
   config when set, so an owner override works without the defaults entry.
2. **`cancel_update_pause` also clears `_restart_wait_bound`** (task requirement) **and restores
   the restart bound on the `plan_restored` path**, where the fork left no bound handling.
3. **The dispatch hold is cleared on a cancelled update pause and on a restart that fails before
   `stop()`**; the fork left it latched. With S4's consumer reading it every tick, a stale hold
   would silently stop all kanban dispatch forever.
4. **plan_gauge carries no `provider` field and `plan_route`/`route` are not ported.** The unit's
   action makes them conditional on S8's status-bar fallback renderer, which S8 **RETIREs**
   ("statusbar provider-fallback chip"), and S6 **RETIREs** the matching contract fields
   (`usage.route` / `session.stats.route` / `plan_gauge.provider`). v1.0.0's `PlanGauge` is a
   strict model (`extra=forbid`), so adding them would fail `session.stats` validation unless
   S6's files were edited (out of slice). The provider-aware gauge computation is kept; the fork's
   Nous Portal stand-in is dropped as the action says.
5. **Cross-slice compatibility seams** (needed for green tests on this branch; harmless after the
   sibling slices land):
   - `_record_lost_attempt` passes `owner=`/`memory=`/`exit_status=`/`owner_closed=` only when
     `record_worker_loss` declares `owner`+`memory` (S4 adds them); `_loss_memory` import is
     guarded.
   - `_hmwa_failed_turn_notice` delegates to the interrupt-aware `failed_turn_notice` only when
     its signature has `interrupted` (S1 adds it); else the v1.0.0 two-way copy.
6. **Tests retargeted, not deleted:**
   - `tests/agent/test_midturn_notice_row.py` is S1's (its subject `agent/interrupt_control.push_notice`
     is explicitly out of this porter's scope) — not ported here; the gateway half of the handoff
     is covered by `tests/gateway/test_completion_midturn_handoff.py` with a duck-typed notice agent.
   - `tests/gateway/test_managed_worker_close_is_a_stop.py` keeps only the loss-state/loss-record
     tests; the close-is-a-Stop half is a RETIRE unit.
   - `tests/hermes_cli/test_kanban_managed_worker_loss.py` is the S4 dispatcher/recovery suite; its
     S5 loss-record assertions are covered by the gateway test above.
   - `tests/gateway/test_kanban_dispatch_hold.py` keeps the S5 setter tests; `tick_kwargs(hold=...)`
     dispatcher tests are S4's half.
   - `tests/gateway/test_restart_interrupt_notice.py`'s fork edit (expects `INTERRUPTED_TURN_NOTICE`
     from the core closer) and `tests/acp_adapter/test_failed_turn_closure.py` are S1's half.
   - `tests/agent/test_turn_contract.py` is S1's end_turn suite; the one-line flag is covered by
     `tests/agent/test_turn_contract_scaffolding.py`.
   - `tests/hermes_cli/test_status_lines_held_during_stream_box.py`'s new fork test covers the
     classic-CLI panel consumer that S6 RETIREs; not ported.
   - Contract validation in `tests/gateway/test_local_viewer_events_turn.py` excludes
     `final_content_replaced` until S6's `events.py` field lands.

## Config keys the owner must set at cutover

- None are required for the S5 core patches. Optional:
  - `agent.restart_wait_timeout` (default 120; `0` = unbounded),
  - `agent.update_restart_wait_timeout` (default 1800; `0` = unbounded).
  Both are read from the user's config.yaml by `gateway/run_config_loaders.py` even though they
  are not in `DEFAULT_CONFIG`.
- Plugin enablement: `plugins.enabled` += `api-call-telemetry`, `gc-tuning`,
  `workspace-path-warning`.
- Install `api-call-telemetry` before the first v1.0.0 turn (series gap otherwise); repoint
  `~/.hermes/scripts/usage_balance.py` and the cost skill SQL at
  `plugin-data/api-calls/data.db` UNION the legacy `state.db.api_calls`.
- Apply `plugins-out/holographic-recall-quiet/recall_indicator_per_platform.patch` to
  `~/.hermes/plugins/holographic/__init__.py` (or set the plugin's global
  `plugins.hermes-memory-store.recall_indicator: false`), then delete
  `display.platforms.<p>.memory_recall_indicator` from the 7 config.yaml files (v1.0.0 ignores it).
- Desktop topology stays v1.0.0's gateway relay (`dashboard.sessions` unset) as decided; the
  embedded tui_gateway equivalents were not ported.

## Broad runs / known baseline failures

- `tests/gateway` (full): see the run recorded in the final report.
- `tests/persistence_sqlite/core` + `tests/session_rules`: 1128 passed, 17 skipped, 1 flaky failure
  (`test_state_db_repair_non_destructive::test_interrupted_snapshot_rolls_back_destination` passes
  standalone; batch-timing flake).
- Pre-existing on `base` (verified on `~/sandbox/v1.0.0/base`, not caused by this branch):
  `tests/gateway/test_stop_path_preload.py` (3), `tests/gateway/test_startup_restart_race.py` (3),
  `tests/tui_gateway` plugins/profiles/cwd-follow (24). The stop/start boot tests fail because the
  sandbox home's `dashboard.public_url` trips the auth-gate refusal.
