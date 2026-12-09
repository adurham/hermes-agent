# S6-cli-config — port notes (branch `port-S6` off pure v1.0.0)

Worktree: `~/sandbox/v1.0.0/port-S6` · base `2e0157dd930` (`v1.0-base` == pure v1.0.0).
Manifest: `audit/out/BUILD_MANIFEST.jsonl`, rows with `"_slice": "S6-cli-config"` and verdict
KEEP / PLUGIN / ADOPT-UPSTREAM. RETIRE rows were not ported.

## Result

- **10 KEEP units ported** (one commit each) + **1 KEEP row recorded as a no-code migration**
  (`memory.auto_apply`: the manifest action is "take v1's DEFAULT_CONFIG"; v1's gate-off path is
  the same end state — see below).
- **8 ADOPT-UPSTREAM + 1 PLUGIN units recorded as owner config migrations** (no core code) — see
  the 26-key table.
- Unported: **none**. Every KEEP unit either has a commit or an explicit no-op/migration record.

| # | Unit | Commit | Tests run (result) |
|---|------|--------|--------------------|
| 1 | `update_contract_gate.py` + `update_cmd.py` blocking gate | `9c5050ec08c` | `tests/hermes_cli/test_update_contract_gate.py` 9 passed; `test_cmd_update.py` 4 passed / 3 skipped |
| 2 | `hermes pause/resume --restart-token` (pause-side) | `2d7b9f794a4` | `tests/hermes_cli/test_pause_restart_token.py` 7 passed; `tests/cron/test_estop.py` 19 passed |
| 3 | idle reaper lazy start | `c2ffc8db585` | `test_idle_reaper_lazy_start.py` + `test_deferred_lease_reaper.py` + `test_cross_process_orphan_ownership.py` 22 passed |
| 4 | notification poller surface filter (hold retired) | `94c3e65d182` | `test_notification_poller_surface_filter.py` 2 passed; `test_bot_live_owner_delivery.py` 3 passed |
| 5 | web_server GC tune + loop-stall reporter | `5eb9440fbe9` | `test_web_server_loop_stall_reporter.py` 2 passed; `test_web_server_boot_handshake.py` 5 passed |
| 6 | `agent.turn_contract` / `turn_continuations` defaults | `e889759bed3` | 2 new tests + `test_config.py` 169 passed / 4 skipped |
| 7 | `skills.lazy_listing` default | `ac4d7c8af70` | 1 passed |
| 8 | `fallback.on_policy_refusal` default | `c283a6755f0` | 1 new test + `test_config.py` 168 passed / 4 skipped |
| 9 | `message.complete.final_content_replaced` | `4d748a10cd2` | 3 new tests + `contracts/test_generated.py` 2 passed; `test_tui_gateway_server_prompt_submit.py` 40 passed |
| 10 | `locales/en.yaml` kanban `interrupted` string | `54752078b71` | 1 passed; `tests/gateway/test_kanban_notifier.py` 14 passed |

**Combined final run** (all ported files + neighbours, from the worktree root):

```
env -u PYTHONPATH <pinned venv>/python -m pytest \
  tests/hermes_cli/test_update_contract_gate.py tests/hermes_cli/test_pause_restart_token.py \
  tests/tui_gateway/test_idle_reaper_lazy_start.py tests/tui_gateway/test_deferred_lease_reaper.py \
  tests/tui_gateway/test_cross_process_orphan_ownership.py \
  tests/tui_gateway/test_notification_poller_surface_filter.py \
  tests/tui_gateway/test_bot_live_owner_delivery.py \
  tests/hermes_cli/test_web_server_loop_stall_reporter.py \
  tests/hermes_cli/test_config_defaults_turn_contract.py \
  tests/hermes_cli/test_config_defaults_skills_lazy_listing.py \
  tests/hermes_cli/test_config_defaults_fallback_policy_refusal.py \
  tests/tui_gateway/test_message_complete_final_content_replaced.py \
  tests/tui_gateway/contracts/test_generated.py tests/hermes_cli/test_locale_kanban_interrupted.py \
  tests/hermes_cli/test_cmd_update.py tests/cron/test_estop.py \
  tests/hermes_cli/test_web_server_boot_handshake.py tests/hermes_cli/test_config.py \
  tests/tui_gateway/test_tui_gateway_server_prompt_submit.py tests/gateway/test_kanban_notifier.py -q
=> 304 passed, 7 skipped in 26.60s
```

The 7 skips are pre-existing (`test_cmd_update.py` 3, `test_config.py` 4), not skips added here.

## Per-unit detail and deviations

### 1. `update_contract_gate.py` + `update_cmd.py` (`9c5050ec08c`)
- New file `hermes_cli/update_contract_gate.py` (fork content) + the five `update_cmd.py` hunks:
  `_rollback_if_pulled_contract_failure`, `_refuse_contract_restart`, the gate call after the
  syntax guard in `_pull_updates`, `contract_gate=` on `_finish_already_up_to_date`, and
  `contract_gate=is_fork` at both call sites.
- **Path-list reconciliation (verified on branch `port-S5`)**: `CONTRACT_TEST_PATHS` keeps all
  three fork paths. S5's queued-head commit `4d1f62bb767` ports both fork-only tests at the same
  paths (`tests/persistence_sqlite/core/test_queued_head_order_parity.py`,
  `tests/gateway/test_startup_detached_recovery_real_store.py`); `tests/contracts/authority`
  already exists on v1. Until S5 merges, the gate runs `tests/contracts/authority` only and names
  the two missing paths in its skip reason (the gate skips individually missing paths by design).
  If S5's port is dropped, trim the list to `tests/contracts/authority` — do not leave a list that
  silently degrades without saying so.
- **Deviation in the drift test**: the fork's test reads `lefthook.yml` and
  `.github/workflows/fork-contract-gate.yml`. S7 ports those files; v1.0.0 has neither gate job.
  `test_the_hook_the_workflow_and_the_updater_run_the_same_list` now checks every layer that
  exists (and skips nothing — it asserts the updater list is non-empty, then checks each present
  layer against it), so it starts enforcing the moment S7 lands.
- `is_fork` still true after the cut (origin stays `adurham/hermes-agent`), so the gate keeps
  firing. Expected cost per GUI update: ~67 s warm, ~200 s cold (per the unit evidence).

### 2. `hermes pause/resume --restart-token` (`2d7b9f794a4`)
- Ported the **pause-side hunk only**, as instructed: `--restart-token` on both parsers,
  `engage(reason=..., restart_token=...)` when tagged, and a narrow `release_restart(token)` on
  resume that never touches an operator's untagged pause.
- **The estop half is NOT in this branch** (`agent/estop.py`: `restart_token`, `RESTART_TOKEN_KEY`,
  `release_restart`, `clear_completed_restart`) — that is S1's unit, and S1's audit verdict is
  **PLUGIN** with an action that explicitly drops `pause.py:19-21,31-33,41-51`. Flag for merge:
  - If S1 keeps the sentinel in core, this pause code works unchanged.
  - If S1 ships it as the hook/script rewrite, **the `--restart-token` path here will refuse
    loudly** ("agent.estop does not support a machine-tagged pause") rather than write an untagged
    sentinel a killed restart would leave behind. Do not silently merge the pause half without
    deciding this: the owner's `hermes_safe_restart.sh` passes the flag on every run.
- **Deviation (defensive)**: plain `hermes pause`/`hermes resume` must keep working on v1, whose
  `engage()` has no `restart_token` parameter. The code only passes the keyword when the caller
  supplied a token (and `_estop_takes_restart_token()` is true); an untagged pause takes the
  original v1 path. The fork passes the keyword unconditionally because its estop always accepts
  it — that would break every plain pause on this tree.
- Tests: parser acceptance plus monkeypatched estop for tagged/plain pause and resume. The fork's
  `tests/gateway/test_estop_restart_boot_clear.py` needs the S1 estop half and was not ported
  here (`tests/cron/test_estop.py` still passes unchanged).

### 3. Idle reaper lazy start (`c2ffc8db585`)
- `tui_gateway/server.py`: import-time `_start_idle_reaper()` removed; lock-guarded start-once,
  named thread `hermes-tui-idle-reaper`, `_ensure_idle_reaper_started()`.
- Call sites: `session_registry._init_session`, `session_registry._claim_or_reuse_live`,
  `methods_session._create_session` (after the record is stored), `compute_host` fallback record.
- Tests: the fork's `tests/tui_gateway/test_foreign_process_lease_reclaim.py` is **rewritten**, not
  deleted, as `tests/tui_gateway/test_idle_reaper_lazy_start.py`. The fork file's lease-source
  tests need `hermes_cli.active_sessions.register_lease_source`, which this slice RETIREs (the audit
  chose lazy start *instead of* the lease-source registry); only the lazy-start contracts remain
  meaningful. The five tests: import starts no thread (subprocess probe), first `_init_session`
  starts it, `session.create` starts it, compute-host fallback starts it, start is idempotent and
  the thread is named.
- `test_deferred_lease_reaper.py` and `test_cross_process_orphan_ownership.py` are identical on v1
  and fork; they pass unchanged.

### 4. Notification poller (`94c3e65d182`)
- **Deviation, per the unit's own conditional**: the fork's `_notification_event_should_hold_for_liveness`
  / requeue block depends on `terminal_backends.process_registry.should_hold_completion_event`.
  The completion-hold trio is **RETIRE** (S5; S1 also retires the nested-child filter), so a hold
  helper would not exist after merge. Implemented the unit's stated fallback: v1's
  `should_surface_notification(evt)` filter at admission in
  `session_notifications._notification_poller_scoped_loop`, dropping child process completions
  (and releasing their in-flight hold) instead of requeueing them while the owner runs. The
  symptom prevented is the same: a child's completion no longer becomes a parent turn mid-task.
- Tests: new `tests/tui_gateway/test_notification_poller_surface_filter.py` (child dropped, owner
  delivered, all-child batch delivers nothing). `test_subagent_completion_hold.py` and the
  liveness-hold cases in `test_tui_gateway_server.py` test the retired hold and are not ported;
  `test_bot_live_owner_delivery.py` passes unchanged.

### 5. web_server GC tune + loop-stall reporter (`5eb9440fbe9`)
- **Deviation forced by cross-slice RETIREs**: the fork's 19-line `_on_server_started` hunk calls
  `gateway.run_startup_liveness.tune_gc_for_long_lived_process` and
  `hermes_cli.loop_watchdog.install`. `hermes_cli/loop_watchdog.py` is **RETIRE** (S4) and S5
  **PLUGINs** the GC tuning (dropping the 37-line core hunk), so importing either after merge
  would crash the dashboard at boot. Implemented the essential reporter inside
  `hermes_cli/web_server.py`: `_tune_gc_for_long_lived_process()` (collect(2), freeze, thresholds
  5000/20/20) and `_install_loop_stall_reporter(loop, ...)` (2 s tick, duration, `attribution=gc
  gen2 in flight` / `gc idle`, faulthandler stack dump to `<hermes_home>/logs/loop_stall_stacks.log`,
  same `event loop stalled %.1fs (GIL pressure suspected)` wording ops greps key on). No
  `tui_gateway/ws.py` `silence_s` hook (that unit is RETIRE).
- If the owner later keeps the fork modules, the two `_best_effort` calls can be swapped back to
  the fork's two calls; the inline block is self-contained and removable.
- Tests: GC thresholds + idempotence; a real asyncio loop reports stalls and arms the stack dump.

### 6–8. Config defaults (`e889759bed3`, `ac4d7c8af70`, `c283a6755f0`)
- Added **only the defaults**; the readers are S1's (`agent/end_turn.py`, the prompt builder's
  `lazy_listing` branch — S1 commit `f58272695d0` — and the policy-refusal guards).
- `agent.turn_contract: false`, `agent.turn_continuations: 20`; `skills.lazy_listing: false`;
  `fallback.on_policy_refusal: false`. The owner sets the first and third to true/false explicitly
  in the live config; defaults stay off.
- `memory.auto_apply` (the 11th KEEP row in BUILD_MANIFEST, absent from the audit note's KEEP-10
  count): its action is "take v1's DEFAULT_CONFIG"; v1's `write_approval=false` path applies
  memory writes directly, matching the owner's end state. **No key added, no commit.** The
  fork-only staging code is C2/S2's call; if `write_approval` is ever turned on, a
  background-review delete would stage instead of apply.

### 9. `message.complete.final_content_replaced` (`4d748a10cd2`)
- `prompt_turn._complete_turn_payload` forwards `final_content_replaced`; the strict
  `MessageCompletePayload` declares `final_content_replaced: bool | None = None`.
- Regenerated `apps/shared/src/gateway-contract.generated.ts` and
  `apps/shared/src/gateway-contract.openrpc.json` with
  `python scripts/gen_gateway_contracts.py` (the generated-contract test is in the unit's tests).
  These are generated artefacts, not hand-edited; include them in the merge.
- Consumers are S8/S7 (`apps/desktop`, `ui-tui`); the flag is inert until they read it.

### 10. Kanban `interrupted` string (`54752078b71`)
- One `locales/en.yaml` line at `gateway.kanban.ping.interrupted`. The event kind and notifier
  formatter belong to the kanban/gateway slices; if those units are retired, retire this string
  with them.

## ADOPT-UPSTREAM / PLUGIN dispositions (no core code)

| Unit | Verdict | Cutover action |
|------|---------|----------------|
| `/reasoning` + `/effort` picker, per-model effort writer (196) | ADOPT | v1 `agent.reasoning_overrides`; delete `agent.reasoning_effort_by_model` (below) |
| `_normalized_model_id` / `_resolve_reasoning_for_model` (42) | ADOPT | same key migration |
| per-model map CLI glue (39) | ADOPT | same key migration |
| `_fire_attention_signals` (68) | ADOPT | set `display.bell_on_prompt: true` where the classic CLI runs; delete `approvals.bell_on_prompt` / `approvals.notify_on_prompt` |
| `delegation.reasoning_effort_by_role` (26) | ADOPT | fold entries into the advanced-delegation `model_map` option `reasoning_effort`; `orchestrator`/`leaf` → `delegation.reasoning_effort` |
| `providers.<name>.request_class_header` (21) | ADOPT | per-class provider aliases on the same base_url with static `extra_headers: {X-MLX-Class: ...}` |
| `kanban.board` / `kanban.cross_board` (20) | PLUGIN | `HERMES_KANBAN_BOARD` per lane profile; cross-board refusal via a `pre_tool_call` plugin on `kanban_create` |
| `hermes_constants.resolve_reasoning_config` by-model branch (17) | ADOPT | already covered by `agent.reasoning_overrides` |
| `web.search_chain` (5) | ADOPT | set `web.search_backend` per profile (default → `searxng`, -pm → `brave-free`), keep `web.keyless_rescue`; `web.by_provider.*` has no v1 equivalent |
| `memory.auto_apply` (KEEP, no-code) | KEEP | take v1 default; safe while `memory.write_approval=false` |

## Owner config migrations — the 26 silent keys

These are exactly the TSV rows with `silent_behaviour_change` starting `Y`
(`audit/out/S6-cli-config.config-keys.tsv`). v1 ignores each without a warning.

| Key | Audit verdict | Cutover |
|-----|---------------|---------|
| `agent.pin_anthropic_token` | RETIRE | drop (latent; only a native Anthropic route would differ) |
| `delegation.reasoning_effort_by_role` | ADOPT | fold into `model_map` option `reasoning_effort`; spawn-role keys → `delegation.reasoning_effort` |
| `fallback.on_usage_window` | UNKNOWN | drop or accept upstream's hard `should_fallback=False` on a 402 |
| `fallback.preflight_usage` | UNKNOWN | drop; v1 has no pre-turn usage check |
| `kanban.board` | PLUGIN | `HERMES_KANBAN_BOARD` per lane profile |
| `kanban.cross_board` | PLUGIN | plugin `pre_tool_call` refusal (or accept the loss) |
| `skills.lazy_listing` | KEEP | **coded here**; set `true` (S1 reader) |
| `terminal.wait_max_timeout` | RETIRE | delete; v1 clamps waits to 300 s |
| `web.search_chain` | ADOPT | `web.search_backend` per profile |
| `agent.reasoning_effort_by_model.<model>` (4 entries) | ADOPT | copy to `agent.reasoning_overrides`; delete the old key (details below) |
| `delegation.model_by_role.<role>` (18/14 roles) | ADOPT | advanced-delegation `model_map` options |
| `delegation.max_iterations_by_role.<role>` | RETIRE | set `delegation.max_iterations: 500` (orchestrator) |
| `delegation.auto_route.*` (6 leaves) | RETIRE | delete; mandatory gate/tier classifier retires |
| `auxiliary.memory_extraction.*` | PLUGIN | moves with the extraction pipeline plugin; register the aux task there |
| `memory.auto_extract` | PLUGIN | moves with the memory provider; LLM extraction stops on core v1 |
| `tools.tool_search.defer_toolsets` | ADOPT | use `tools.tool_search.defer` |
| `tools.tool_search.keep_eager_tools` | ADOPT | use `tools.tool_search.defer` |
| `web.by_provider.<provider>.search_backend` | RETIRE | single `web.search_backend` (per-provider map gone) |
| `curator.hot_tier_audit` (+ `_dry_run`) | RETIRE | delete; the audit stops |
| `curator.hot_tier_audit` | RETIRE | delete (leaf row of the same key) |
| `curator.hot_tier_audit_dry_run` | RETIRE | delete |
| `auxiliary.memory_extraction.timeout_per_turn` | PLUGIN | with the extraction pipeline plugin |
| `auxiliary.memory_extraction.timeout_session_end` | PLUGIN | with the extraction pipeline plugin |
| `delegation.auto_route.mandatory_allow` | RETIRE | delete |
| `display.platforms.discord.memory_recall_indicator` | RETIRE | delete (no v1 reader) |
| `providers.studio-mlx.request_class_header` | ADOPT | static per-class provider aliases + `extra_headers` |

### `agent.reasoning_effort_by_model` → `agent.reasoning_overrides` (required)

v1 never reads the old key. The owner's **default profile** has:

```
claude-sonnet-5-5: medium
deepseek-v4.1-flash: max
deepseek-v4.1-flash:1017: max
deepseek/deepseek-v4.1-flash-1017: max
```

with global `agent.reasoning_effort=max`. Copy those four entries verbatim to
`agent.reasoning_overrides`, then **add an explicit `claude-sonnet-5-5[1m]: medium`**: the
in-use model id is `claude-sonnet-5-5[1m]` (~215 sessions), which matches neither tree's matcher,
so without the explicit key it runs at the global `max` instead of the intended `medium`. The six
`-pm` profiles carry `{deepseek-v4.1-flash: xhigh, claude-sonnet-5-5: max}` with global `ultra`;
the same copy applies, and their actual `deepseek-v4.1-flash:1017` id needs an explicit
`:1017` entry if the `xhigh` is meant to apply.

### `display.interrupt_key: 'escape'`

Owner-set in the root config + all 6 profiles. v1 has **no reader for it** (and the fork's own
reader was only the classic-CLI default at `cli_config_load.py:219`, which the audit retires).
On v1 the classic CLI keeps Ctrl+C. Either delete the key or accept Ctrl+C; do not expect Esc to
interrupt without a core patch.

## Managed scope — all-or-nothing revert wave (flag for merge)

`hermes_cli/managed_scope.py` removal is **hard-lockstep** across these files. Reverting only one
side leaves an unguarded call to a fork-only name (`AttributeError` at startup):
`hermes_cli/config.py` (also restores `_strip_dotted_keys` / `_strip_managed_keys_for_save`),
`hermes_cli/config_managed_save.py` (delete), `hermes_cli/config_show.py`,
`hermes_cli/doctor_config.py`, `hermes_cli/env_loader.py`,
`tui_gateway/methods_onboarding.py`, `tui_gateway/agent_factory.py`,
`plugins/config_backends/remote/backend.py` (S7), `tools/mcp/handlers.py` (ManagedScopeError catch)
and `tools/mcp/policy.py` (S2).

Same revert wave (secondary consumers; harmless only if the core module is gone):
`hermes_cli/approval_policy_floor.py` + `hermes_cli/profiles.py`,
`hermes_cli/plugins_discovery.py` / `plugins.py` / `web_server_dashboard.py`,
`hermes_cli/source_check.py`, `hermes_cli/mcp_startup.py`, `hermes_cli/commands.py`,
`tools/website_policy.py`, `tools/url_safety.py`, `tools/tool_backend_helpers.py`,
`agent/coding_context.py`, `gateway/run_bootstrap.py`.

## Cross-slice dependencies to check at merge

- **S5** (`port-S5`): gate test paths (`4d1f62bb767`) — present at the expected paths; all three
  gate paths will run after merge. S5 also RETIREs the completion-hold trio used by the fork's
  poller hold — hence the drop-filter deviation above.
- **S1** (`port-S1`): `skills.lazy_listing` reader (`f58272695d0`), turn-contract enforcement,
  `on_policy_refusal` guards. `agent/estop.py` restart-token verdict is **PLUGIN** — resolve with
  the pause CLI half before merging (see unit 2).
- **S4**: `hermes_cli/loop_watchdog.py` is RETIRE; **S5**: `tune_gc_for_long_lived_process` is
  PLUGIN. Hence the inline web_server reporter.
- **S7**: `lefthook.yml` + `.github/workflows/fork-contract-gate.yml` — the gate drift test starts
  checking them automatically once they exist.
- **S8**: desktop/Ink consumers of `final_content_replaced`; the generated TS contract in
  `apps/shared/` is included in this branch.
