# NOTES — S4-kanban-cron port

Branch `port-S4`, nine commits off pure `v1.0.0` (`2e0157dd930`). Every commit is green on the
tests listed below except where a named pre-existing failure is called out (those fail identically
on an unmodified `v1.0.0` tree in this environment — no D-Bus/systemd, and a `home_io_guard`
scratch path).

Test runner used throughout (PORTER.md's venv; pytest was installed into it): 

```
cd ~/sandbox/v1.0.0/port-S4
env -u PYTHONPATH /home/adam.durham/.hermes/installs/1ceaac7b2ad6158b/environments/70dd5f75a2e24901ac1a83cf8a4d0e5f/venv/bin/python -m pytest <paths> -q
```

## Commits

| # | commit | unit |
|---|--------|------|
| 1 | `b1f391c8acd` Give each managed worker its own memory-capped systemd scope | U3 worker_cgroup |
| 2 | `116498fdff3` Skip an oversized non-executable data file in command position | U5 lifecycle_guard |
| 3 | `e85539354e7` Hold the embedded kanban dispatcher while a restart or drain waits for idle | U8 dispatch hold |
| 4 | `35c0336ddf3` Record a machine-readable settlement on every completion/review handoff | U0 settlement (write path only) |
| 5 | `71e0cbc4595` Declare and forward settlement/subject/subject_sha256 on the completion tools | U6 tool args |
| 6 | `d7d7b632168` Keep the worker pid when the terminal-worker reaper ends a run | U7 reaper |
| 7 | `81762fc74a8` Book a host failure as infrastructure instead of charging a crash | U1 host-failure accounting |
| 8 | `dff7dfcee22` Wait out a planned gateway restart in the kanban worker client | U2 worker client |
| 9 | `249c2119ed3` Count an owner-interrupted attempt as dispatcher activity | U4 glue |

## Per unit

**U0 settlement — PORTED, write path only (as instructed).** `hermes_cli/kanban_db.py` (constants,
`SettlementError`, `settlement_from_prose`, `settlement_roots`, `_subject_candidates`,
`_resolve_subject`, `_file_sha256`, `_classify_settlement`, `_task_workspace_path`; the
`settlement`/`subject_*` columns on `tasks` and `task_runs`; `_end_run`/`_end_or_synthesize_run`/
`_synthesize_ended_run`; `complete_task` + `request_review` args, verification, review-inheritance
and event payloads), `hermes_cli/kanban_db_connect.py` (additive migrations). The fork's audit half
(`unsettled_greens`, `classify_settlements`, `reconcile_settlements`, `settlement_attribution`, the
`unsettled`/`classify-settlements`/`reconcile-settlements`/`settlement-attribution` CLI, the
publish-ledger/watch readers, `LEGACY_*`/`ATTRIB_*`/`PATH_*` constants) is **not** ported — the
owner's decision in the manifest's action option (2). Its tests
(`test_kanban_settlement_classify_20261125.py`, `test_kanban_settlement_attribution_20261125.py`,
and the audit cases inside `test_kanban_settlement*.py`) are therefore not carried; the write-path
cases are. **DEVIATION from the unit's `action`:** the unit recommends KEEP of the whole subsystem
(~2,230 lines); per the brief only the ~600-line write path landed.
Tests: `tests/hermes_cli/test_kanban_settlement.py` (6), `test_kanban_settlement_roots_20261125.py`
(4), `tests/tools/test_kanban_tools.py -k Settlement` (3) — 13 passed. `test_kanban_db.py`:
51 passed, 3 pre-existing failures (worktree materialisation, no-D-Bus spawn, PYTHONPATH pin) that
fail identically on unmodified v1.0.0.

**U6 tool schema/handler args — PORTED.** `tools/kanban_tools_schemas.py`,
`tools/kanban_tools.py` (`_opt_lower`, three args on both handlers, `SettlementError` →
recoverable tool error naming "Nothing changed"). v1.0.0's strict `_kanban_handler` no longer
rejects `settlement`/`subject`/`subject_sha256` (the exact `unknown parameter(s)` regression).
Tests: 3 new cases in `tests/tools/test_kanban_tools.py::TestSettlementArguments` — passed; whole
file 63 passed.

**U1 host-failure accounting — PORTED.** `hermes_cli/kanban_db_dispatch.py`: `_INFRA_FAILURE_RE`,
`_INFRA_AMBIGUOUS_RE`, `INFRA_STRIKE_FREE_LIMIT`, `_infrastructure_failure`,
`_strike_free_exhausted`, `_infrastructure_verdict`, `_silent_crash`, `_DeadWorker.
infrastructure`/`.owner_interrupted` (+`run_outcome`), `_stamp_infrastructure`,
`_mark_crash_event_infrastructure`, `_mark_owner_interrupt`, the `_account_crashes` silent
cross-lane burst branch, `_crash_assignees`, `reopen_infrastructure_gave_ups`,
`reclassify_silent_burst_gave_ups` and their `_dispatch_once_locked` calls,
`DispatchResult.owner_interrupted/infrastructure_reopened/silent_burst_reclassified`.
`hermes_cli/kanban_owner_recovery.py`: `owner_attempt_interrupted`, `owner_interrupt_error`,
`OWNER_INTERRUPT_TEXT`, `planned_restart_loss`, `loss_evidence`, `_gib`, `_exit_clause`; the
`owner_attempt_note` evidence suffix; and unit 2's `_run_worker_result` + FENCED (`unknown`)
admission clause in `owner_attempt_provably_over` (landed here because U1's own
`test_kanban_owner_interrupt` needs it — see deviations). `hermes_cli/kanban_db.py`:
`release_stale_claims` books a host-shaped reclaim as infrastructure; imports
`_infrastructure_verdict`. CLI: `hermes kanban reclassify-silent-bursts` (`kanban.py`,
`kanban_ops.py`, `kanban_parser.py`) and the dispatch text lines for reopened/reclassified cards.
`gateway/kanban_watchers_notifier.py`: `interrupted` in `TERMINAL_KINDS` + formatter.
Tests: `test_kanban_infrastructure_recovery.py` (25), `test_kanban_silent_burst.py` (17),
`test_kanban_owner_interrupt.py` (8), `test_kanban_owner_receipt_reclaim.py` (15),
`test_kanban_managed_worker_loss.py` (21) — 86 passed.
`_worker_slice_pressure_level` (the 75%/90% slice throttle) is **not** carried: its own manifest unit
is RETIRE, and PORTER.md says to ignore RETIRE units; U1's action only ties it to worker_cgroup,
which is kept. Flagged for the owner — if the throttle is wanted it is a ~60-line follow-up in
`kanban_db_dispatch.py` + `_tick_spawn_budget`.

**U2 worker client — PORTED.** `hermes_cli/kanban_worker_client.py`: `RESTART_WAIT_BUDGET_S`
(2400 s), `_planned_restart`, `_planned_restart_in_flight`, `_restartable` (planned-restart clause
over v1.0.0's `gateway_owner_restart.restartable`), restart_at budget accounting in `run()`,
`UNKNOWN_RESOLUTION_GRACE_S`/`_unknown_grace_s`/`_attempt_result`/`_await_receipt` unknown grace,
`_exit_code` interrupted notice + `_refusal_record`/`_refusal_sentence`/`_record_refusal` with a
`dispatch_refused` event, `_task_boards`, env passthrough for the grace knob.
`gateway/session_kanban.py`: `_loss_memory`, `_planned_restart_evidence`, `_UNOBSERVED`,
`record_worker_loss(..., owner=, exit_status=, owner_closed=, memory=)` writing `memory`,
`exit_status`, `owner_closed`, `planned_restart`, `owner` into the `worker_lost` payload.
Tests: `test_kanban_worker_restart_patience.py` (13), `test_kanban_worker_restart_wait.py` (3),
`test_kanban_worker_unknown_receipt.py` (9), `test_kanban_worker_session_source.py` (4) — 29 passed.
**UNPORTED test file:** `tests/gateway/test_planned_restart_marker_cli.py` imports
`gateway.restart_notice.stamp_planned_restart_unless_stamped`, a fork-only writer in S5's file
(`gateway/restart_notice.py`) — the marker WRITER is S5's, this slice only reads the marker.
**Removed from the ported test file with a note in its docstring:** three tests in
`test_kanban_managed_worker_loss.py` that drive `gateway.session_managed_worker._record_lost_attempt`
/ `ManagedWorker.loss_state` — that CALLER is `gateway/session_managed_worker.py`, which no S4 unit
lists. `record_worker_loss` accepts the evidence; the caller-side plumbing belongs with that file's
slice. They are: drain-time owner state, SIGKILLed child's wait status, and `close()` writing no
loss note.
**DEVIATION:** `kanban_owner_recovery.py`'s `_run_worker_result`/fenced clause is part of U2's
action but is committed inside U1 (see above); the U2 commit carries the client and the board-side
recorder.

**U3 worker_cgroup — PORTED.** `hermes_cli/worker_cgroup.py` (355 lines, byte-identical to the
fork) + `tests/hermes_cli/test_worker_cgroup.py` (12) + `tests/agent/test_managed_worker_cgroup.py`
(3 tests, `skipif` until `agent.managed_worker` has `_adopt_worker_cgroup`). 15 passed, 3 skipped.
`agent/managed_worker.py` is **NOT edited** (S1 owns it). The one-line adoption call S1 must add in
`main()`, after the bootstrap frame validates and before `execute()`:

```python
from hermes_cli.worker_cgroup import _adopt_worker_cgroup  # or the public name in that module
_adopt_worker_cgroup()          # 1 call; see the module docstring for the env knobs
```

`~/.config/systemd/user/hermes-workers.slice` (+ `.d/*.conf` for MemoryMax) stays outside the repo.

**U4 glue — PORTED (trimmed).** `hermes_cli/kanban_db.py`: `owner_interrupted` added to
`_TICK_ACTIVITY_FIELDS`. The Task dataclass `settlement`/`subject_*` fields and the
`tasks`/`task_runs` schema columns landed with U0, `worker_reaped_at` with U7. `capacity_resumed`
and `park_ceiling` glue is **not** carried (U12 is ADOPT-UPSTREAM).

**U5 lifecycle_guard — PORTED.** `cron/lifecycle_guard.py`: `_is_unexecutable_data_file`, the
`direct` flag threaded through `_references_with_mode_at`/`_walk_candidates`/
`_contains_unsafe_gateway_action`; a >1 MiB non-executable, NUL-leading file named in command
position is treated as data. Tests `tests/cron/test_lifecycle_guard_datafiles.py` (39 with the
heredoc sibling) — passed; the wider lifecycle set has 3 pre-existing `home_io_guard` scratch-path
failures, identical before and after.

**U7 reaper — PORTED.** `hermes_cli/kanban_db_dispatch.py` reap now records
`task_runs.worker_reaped_at` and keeps `worker_pid`/`worker_started_at`;
`hermes_cli/kanban_db.py` SCHEMA_SQL + `hermes_cli/kanban_db_connect.py`
(`_TASK_RUN_COLUMNS`, `_REBUILD_SPECS`) carry the column; `gateway/session_kanban._watch_submitter`
docstring states the contract. Tests `tests/hermes_cli/test_kanban_terminal_worker_reaper.py` (4)
+ `tests/gateway/test_session_kanban_submitter_watch.py` (4) — 8 passed.

**U8 dispatcher hold — PORTED.** `gateway/kanban_watchers.py` reads `runner._dispatch_hold` and
passes `bool(hold)` into `tick_once`; `gateway/kanban_watchers_dispatcher.py` gains
`tick_kwargs(hold)` forcing `max_spawn=0`. Tests `tests/gateway/test_kanban_dispatch_hold.py` (4) +
`test_kanban_dispatcher_live_caps.py` (4) — 8 passed. **S5 must add the setters** (verified line
numbers, v1.0.0):
- `gateway/restart_when_idle.py` in `request_restart`, after `runner._restart_task_started = True`
  (~:248): `runner._dispatch_hold = {"reason": "restart requested", "since": time.time()}`
- `gateway/run_shutdown.py::_enter_external_drain` (~:726): same dict with
  `"reason": "external drain"`; `_exit_external_drain` (~:738) clears it only when
  `isinstance(hold, dict) and hold.get("reason") == "external drain"`.
- `gateway/run_runtime_init.py` (~:62): initialise `self._dispatch_hold = None` and
  `self._dispatch_hold_logged = False` (optional — the watcher uses `getattr` defaults).

**U9 DB-shape compatibility — RISK RECORD, verified.** Probe over a COPY of
`~/sandbox/v1.0.0/home/kanban.db` (the live fork board: 2,608 tasks, 27,700 runs, 191,752 events,
196 scheduled, 2,156 done, 127 deferred + 887 landed settlements, 1 `parked_capacity` row, and
fork-only event kinds `capacity_resumed` 317, `infrastructure_recovered` 74, `interrupted` 87,
`parked_capacity` 454, `retirement_declared` 7, `settlement_classified` 59,
`settlement_reconciled` 16) with the PORTED code, run from the worktree root:
- opened and migrated additively; **row counts unchanged** (tasks/runs/events identical);
- `tasks.scheduled_until` (upstream's column, absent from the fork board) was ADDED and coexists
  with `park_ceiling`, `settlement`, `subject_path`, `subject_sha256`, `subject_state`;
  `task_runs.worker_reaped_at` + `task_runs.settlement` present; the 196 `scheduled` rows survive;
- a `settlement='landed'` fork row reads as `Task(settlement='landed', subject_state='present',
  scheduled_until=None)`; the `parked_capacity` row reads (kind simply not resumable here);
- the ported write path worked on that board: a completed landed claim (sha verified) and a prose
  deferral both recorded task+run+event correctly;
- `PRAGMA integrity_check` → ok afterwards.
Probe script kept out of the tree at `~/.hermes/cache/scratch/s4probe/probe_db_compat.py`; the copy
was `~/s4probe-data/kanban.db` (never the live file).
Caveat: the probe process must run outside `~/.hermes` (a delegated-child marker fences paths under
it read-only, which silently skips migrations — this bit the first probe run).

**U10 unattended-push collision — NOTE ONLY (no code).** v1.0.0's `approval/gate.py:895-903` refuses
`git push` to main/master, `gh pr merge`, `gh api` writes and `gh release` for any Hermes-started
turn and every Kanban worker when `approvals.single_query_mode/unattended_mode/cron_mode` is deny
(the owner's config: deny in the default and all six profiles). Consequence for the fork's
fork-maintenance cards: the first card that tries `git push origin main` gets `BLOCKED: Command
writes to a remote repository ... started by a Hermes turn` and cannot finish its landing step.
Owner decision required before cutover — option (1) add
`"git push to main/master (default branch)"` to `command_allowlist` in the DEFAULT profile config
(probe: flips the worker push to approved; entries are per profile so lanes stay refused);
option (2) keep the gate and have those cards stop at `git push origin <branch>` + owner merge;
option (3) `approvals.single_query_mode: approve` — do NOT (disables every other guard).
No code in this branch depends on this; nothing to merge.

**U11 kanban_retire / kanban_archive — PLUGIN (out of tree).**
`~/sandbox/v1.0.0/plugins-out/s4-kanban-retire/` — `plugin.yaml` (`provides_tools:
[kanban_retire]`), `__init__.py` (new `kanban_retire` tool on toolset `kanban`; refuses the
caller's own card and delegate children; writes `<board dir>/retirement-queue.json` atomically;
appends the `retirement_declared` event with a plain INSERT), `apply_retirements.py` (orchestrator
applier: `--board`/`--all-boards`, runs `hermes kanban archive <id>`, records the actor/reason/
declared_by as a kanban comment, drains the queue, `<queue>.applied.jsonl` audit, idempotent),
`cron/kanban-retire-applier.json` (no_agent, every 1 min), `README.md`, and
`tests/test_kanban_retirement.py` (17 passed). `kanban_archive` is deliberately NOT provided (CLI
`hermes kanban archive` is the orchestrator path). `hermes plugins validate` → passed (15 ✓).
**U14** (cron tick calls `apply_all_boards`) folds into that cron applier — `cron/scheduler_tick.py`
is NOT edited.
Cutover: copy `apply_retirements.py` to `$HERMES_HOME/scripts/kanban-retire-applier.py`, create
`hermes cron create '1m' --name kanban-retire-applier --script kanban-retire-applier.py --no-agent
--deliver local`, enable the plugin.

**U13 kanban.board lane pin / cross_board refusal — PLUGIN (out of tree).**
`~/sandbox/v1.0.0/plugins-out/s4-kanban-board-pin/` — `plugin.yaml` (`provides_hooks:
[pre_tool_call]`), `__init__.py` (`on_pre_tool_call` acts only on `kanban_create`; reads the
assignee profile's `kanban.board`/`kanban.cross_board` from its `config.yaml`; resolves the target
board as `args.board` → `HERMES_KANBAN_BOARD` → `<root>/kanban/current` → `default`, mirroring
v1.0.0 `get_current_board`; blocks with the one-line refusal below; fails open on read errors,
closed on a resolved violation), `README.md`, `tests/test_board_pin.py` (20 passed). `hermes
plugins validate` → passed.
Refusal: `refused: the <lane> lane is pinned to board '<pin>' (kanban.board) and '<target>' is not
in its kanban.cross_board list. ... File on '<pin>', or add '<target>' to kanban.cross_board ...`.
Cutover: set `kanban.board` (+ optional `kanban.cross_board`) per lane profile; put
`HERMES_KANBAN_BOARD` in each lane's environment (route 1 from the unit's action); enable the
plugin. Not covered: CLI `hermes kanban create`, and redirect-to-pin (a foreign target is refused,
not redirected).

**U12 parked_capacity block kind — ADOPT-UPSTREAM (no code).** v1.0.0 keeps `scheduled` parks +
`unblock`; the no-failure/no-triage/FIFO semantics are reproducible. Owner must change before the
cut: move `~/.hermes/scripts/kanban_mint_cap.py` from `block --kind parked_capacity --ceiling N` to
`kanban schedule <id> <reason>`, and replace `resume-capacity` with a FIFO loop that `unblock`s the
oldest `scheduled` cards while `ready_count < ceiling` (the script already counts ready per lane);
update `digest_context.py` / `blocked_wake.py` to count `status='scheduled'` with the mint-cap park
reason instead of `block_kind`. Until then `kanban block --kind parked_capacity` exits non-zero on
v1.0.0 (probed: `block kind must be one of [capability, dependency, needs_input, transient]`) and
the 1-minute cron prints `park failed` every tick. No v1.0.0 code in this branch touches it.

## Cross-slice leftovers (for the merge owner)

1. `agent/managed_worker.py` — add the `_adopt_worker_cgroup` call (S1; text above). Until it
   lands, `tests/agent/test_managed_worker_cgroup.py` skips and managed workers stay unscoped.
2. `gateway/systemd_scope.py` — the fork's public `restart_safe_scope_available(*, fresh=False)`
   is NOT in v1.0.0 and that file is not in any S4 unit. `kanban_db_dispatch._scope_precondition_available`
   therefore falls back to v1.0.0's cached `gateway.systemd_scope._systemd_run_user_scope_available`
   (TTL re-probe). If another slice ports the public helper, the fallback prefers it automatically.
3. `locales/en.yaml` — add `gateway.kanban.ping.interrupted` (S6, per the unit). Until then the
   notifier renders the bare key for `interrupted` events (t() falls back to the key, never raises).
4. `gateway/restart_when_idle.py` / `run_shutdown.py` / `run_runtime_init.py` — the three
   `_dispatch_hold` setters listed under U8 (S5).
5. `gateway/session_managed_worker.py` — `ManagedWorker.loss_state` / `_record_lost_attempt` must
   pass `owner`/`exit_status`/`owner_closed`/`memory`; the three omitted tests belong there.
6. `hermes_cli/config_defaults.py` (S6) — `kanban.settlement_roots`, `kanban.board`,
   `kanban.cross_board` defaults, per the units. This branch reads them; it does not declare them.

## Config keys the owner must set at cutover

- `kanban.settlement_roots: [~/ps5-loader]` (ps5-pm profile) — without it a RELATIVE subject
  resolves only against the card workspace and a landed claim can be downgraded to deferred.
- `kanban.board` / `kanban.cross_board` per lane profile (board-pin plugin), and
  `HERMES_KANBAN_BOARD` in each lane's environment.
- `approvals` decision from the U10 note (command_allowlist entry in the default profile only).
- The mint-cap script migration from the U12 note.
- `HERMES_KANBAN_UNKNOWN_GRACE_SECONDS` (optional; default 120, 0 = never wait).
- Enable the two plugins (`hermes plugins enable s4-kanban-retire s4-kanban-board-pin`) and the
  retirement cron applier.
