# S1 (agent core) — port notes

Branch `port-S1`, base `v1.0-base` == pure `v1.0.0` (`2e0157dd930`).
Slice `S1-agent-core`: **32 KEEP units in the manifest → 32 ported, 0 unported.**
32 unit commits + this notes commit. No uncommitted changes.

The hand-off brief numbered the last pass's units 22 and 25/28–31; this file uses the manifest's
unit titles (numbers are only used where the manifest itself uses them, e.g. "part 3 of 4").

## Test evidence

Interpreter, from the worktree root:

```
env -u PYTHONPATH /home/adam.durham/.hermes/installs/1ceaac7b2ad6158b/environments/70dd5f75a2e24901ac1a83cf8a4d0e5f/venv/bin/python \
  -m pytest <files> -q
```

- **Slice verification (this pass):** the union of every S1 KEEP unit's declared test files — 32
  files — in one run: **839 passed, 1 warning, 192 s** (`-p no:randomly`). The warning is
  `hermes_state.SessionDB` deprecation from the fork-ported real-agent test; the rest of the tree's
  agent tests still use the same API.
- The six units ported in this pass also each have their own command + result below.
- The earlier pass left no notes. Its per-unit runs were not witnessed by this pass; the "declared
  tests" column for those units is re-covered by the 839-pass run above, not by a per-commit log.

## Units ported in this pass (the tail)

### 1. `agent/interrupt_control.py` — push_notice / _drain_pending_notices / withdraw_notice / requeue_drained_notices

- **Commit:** `8080c6b3da4` "Buffer a machine notice for the running turn instead of the next one"
- **Files:** `agent/interrupt_control.py`, `tests/agent/test_midturn_notice_row.py` (new)
- **What:** a `(ticket, text, display_kind, display_metadata)` buffer (`_pending_notices`), its own
  ticket-fate map (`_notice_ticket_fates`), and the three-method API, all under
  `_ic_lock(agent, "_pending_notices_lock")`. `requeue_drained_notices` puts drained parts back with
  their tickets reading unconsumed.
- **Tests:** `tests/agent/test_midturn_notice_row.py tests/agent/test_steer.py` → **40 passed**
- **Deviations:**
  - **No `_fold_dropped`.** The fork's `interrupt()` diff carries the redirect/steer fold in the
    same file; that is a separate RETIRE unit and is not ported (the branch's `interrupt()` is
    unchanged).
  - **No constants.** `STOP_INTERRUPT_REASON` / `SUPERSEDE_INTERRUPT_REASON` were already published
    by `bf0d26744cd`; `turn_failure_copy` imports `STOP_INTERRUPT_REASON` from this module, so the
    constants stay where they are and this commit adds none.

### 2. `agent/agent_init.py` — `_CONTROL_STATE` notice slots

- **Commit:** `804a96be0e5` "Declare the notice buffer and its lock in the control state"
- **Files:** `agent/agent_init.py`, `tests/agent/test_midturn_notice_row.py`
- **What:** `"_pending_notices": None`, `"_pending_notices_lock": threading.Lock` beside the steer
  buffer.
- **Tests:** `tests/agent/test_midturn_notice_row.py tests/agent/test_steer.py` → **41 passed**
- **Deviations:** the fork's hunk at L447–461 also declares `_last_redirect_degraded_to_steer`; **not
  ported here** — it belongs to the TUI busy-redirect confirmation chain (S6), see cross-slice.

### 3. `agent/prompt_builder.py` — `notice_user_row()`

- **Commit:** `597cc4876c8` "Build the notice row as its own typed user row"
- **Files:** `agent/prompt_builder.py`, `tests/agent/test_midturn_notice_row.py`
- **What:** the standalone `role:user` row with the caller's `display_kind`/`display_metadata` and
  **no** out-of-band user marker. Added next to `steer_user_row`; `lazy_listing` and the rest of the
  file untouched.
- **Tests:** `tests/agent/test_midturn_notice_row.py tests/agent/test_prompt_builder.py` → **72 passed**
- **Deviations:** none.

### 4. `agent/turn_iteration_prep.py` — `_drain_midturn_notices` + its call site

- **Commit:** `a2f32c4567c` "Drain mid-turn notices into the iteration as their own rows"
- **Files:** `agent/turn_iteration_prep.py`, `tests/agent/test_midturn_notice_row.py`
- **What:** the drain runs at the pre-API seam immediately after the steer drain (before the
  run-budget wrap-up), inserts one `notice_user_row` per part after the newest `tool` row, and with
  no tool row requeues the parts so the push settles undelivered.
- **Tests:** `tests/agent/test_midturn_notice_row.py tests/agent/test_turn_iteration_prep.py
  tests/agent/test_iteration_budget_warning.py` → **26 passed** (includes a real `AIAgent` +
  `prepare_iteration` seam test)
- **Deviations:** **commit order.** The brief lists this unit before the row helper, but the drain's
  only row builder is `notice_user_row`; committing the drain first would leave a commit whose
  delivery path raised `ImportError`. The row helper (unit 3 above) lands first, the drain second;
  the two are one coherent chain and both are in the same four-commit sequence.

### 5. `agent/turn_context.py` — per-turn notice init: **nothing to port**

The fork's `turn_context.py` diff (`git diff v0.23.6 HEAD -- agent/turn_context.py`) is entirely
other units: silence-guard counters, cache-strip arm, empty-response fallback restore, memory-recall
bindings, turn-contract clear, delegation identity in the log line, usage preflight. No notice-buffer
init, and `git grep _pending_notices -- agent/turn_context.py` on the fork has no hits. The notice
buffer is deliberately **not** reset per turn (a notice that survives a turn boundary is settled by
its delivery, via the ticket fates), so no commit for this unit.

### 6. `agent/agent_init.py` — `auto_recovery_identical_failure_limit` read

- **Commit:** `fca753f7a17` "Read the identical-failure limit for the auto-recovery ladder"
- **Files:** `agent/agent_init.py`, `tests/agent/test_turn_recovery_autorecover.py`
- **What:** 6 lines after `_auto_recovery_cycles`, default 2, clamped at 0 (0 disables the breaker),
  bad value falls back to 2.
- **Tests:** `tests/agent/test_turn_recovery_autorecover.py tests/agent/test_meta_agent_init.py` →
  **13 passed**
- **Deviations / caveat:** on the pure v1.0.0 tree the value is **inert**. Its consumer
  (`agent/turn_recovery_autorecover.py`'s breaker, `agent/turn_retry_state.py`,
  `agent/turn_api_error.py`) is a **PLUGIN** unit, not core, and the `config_defaults.py` key is an
  **S6 RETIRE** unit. The read is ported as the KEEP unit requires, and it takes effect when/if the
  breaker plugin is installed (or the key is set by the owner).

### 7. `agent/prompt_builder.py` — KANBAN_GUIDANCE 'Settlement' bullet

- **Commit:** `1059af46695` "Tell kanban workers how a deferred completion settles"
- **Files:** `agent/prompt_builder.py`, `tests/agent/test_prompt_builder.py`
- **What:** the `**Settlement.**` bullet verbatim from the fork: `settlement='deferred'`,
  `subject=<path>`, `hermes kanban unsettled`, the automatic deferral classification and the
  downgrade of a `landed` claim naming an absent subject.
- **Tests:** `tests/agent/test_prompt_builder.py tests/agent/test_system_prompt.py` → **144 passed**
- **Deviations:** none in text. **Dependency:** the schema the bullet documents
  (`kanban_complete(settlement=, subject=)`) is **S4's** KEEP unit and is not on this branch yet —
  the guidance is forward-looking until S4 lands (see cross-slice).

## Units ported by the earlier pass (26 commits)

All 32 declared test files re-ran green in the slice verification above. Titles are the manifest's,
shortened; `declared tests` are the files the unit names (bracketed case lists dropped).

| # | Unit | Commit | Files | Declared tests |
|---|------|--------|-------|----------------|
| 1 | turn-close contract: end_turn tool + decision table + turn_final_response site | `7492cce7aab` | `agent/end_turn.py`, `agent/turn_final_response_contract.py`, `agent/turn_final_response.py`, `agent/background_review.py` | `tests/agent/test_turn_contract.py` |
| 2 | end_turn inline-executor registration | `39ba150df17` | `agent/inline_tool_executors.py` | `test_turn_contract.py` |
| 3 | turn-contract nudge flags marked ephemeral scaffolding | `fe63ec040a6` | `agent/conversation_compression_scaffolding.py`, `session_rules/turns.py` | `test_turn_contract.py` |
| 4 | turn-close wiring: register_end_turn after toolset assembly | `0d5a1f44df3` | `agent/agent_init.py`, `agent/agent_runtime_helpers.py` | `test_turn_contract.py`, `tests/tools/test_tool_search.py` |
| 5 | `tool_snapshot._reinject_end_turn()` on both rebuild paths | `e971a9a9ab9` | `agent/tool_snapshot.py` | `test_turn_contract.py` |
| 6 | end_turn appended to the request tool list (last mile) | `cf51fe17645` | `agent/chat_completion_helpers.py` | `test_turn_contract.py` |
| 7 | turn-contract clear at turn start | `1734423dab7` | `agent/turn_context.py` | `test_turn_contract.py`, `tests/agent/test_turn_context.py` |
| 8 | turn-contract guidance block in the system prompt | `6a4315c6d5c` | `agent/system_prompt.py` | `tests/agent/test_system_prompt_restore.py` |
| 9 | anti-flap primary-restore hold (`fallback_cooldown`) | `2f09cec9a0e` | `agent/fallback_cooldown.py`, `agent/agent_runtime_helpers.py` | `tests/agent/test_primary_restore_hold.py` |
| 10 | arm the anti-flap hold in `try_activate_fallback` | `0c59eb89b65` | `agent/chat_completion_helpers.py` | `test_primary_restore_hold.py`, `test_provider_fallback.py` |
| 11 | `skills.lazy_listing` pointer prompt | `f58272695d0` | `agent/prompt_builder.py` | `tests/agent/test_prompt_builder_fork.py` |
| 12 | per-provider request-class header (`request_class.py`) | `f1a3b9af780` | `agent/request_class.py`, `agent/auxiliary_client.py`, `agent/background_review.py`, `hermes_cli/config.py`, `hermes_cli/config_providers.py` | `tests/agent/test_request_class.py` |
| 13 | request-class header merged into the main-loop build | `c534910f3a3` | `agent/chat_completion_helpers.py` | `test_request_class.py` |
| 14 | `fallback.on_policy_refusal` reader | `8648ac6e050` | `agent/error_classifier.py` | `tests/agent/test_error_classifier.py` |
| 15 | refusal veto inside `try_activate_fallback` | `3959300b62b` | `agent/chat_completion_helpers.py` | `tests/agent/test_provider_fallback.py`, `tests/agent/test_content_policy_refusal_stop_details.py` |
| 16 | aux-request connect-phase cap (10 s) | `45ebf0e795d` | `agent/auxiliary_client.py` | `tests/agent/test_auxiliary_connect_timeout.py`, `test_auxiliary_compression_timeout_floor.py`, `test_compression_fallback_budget.py` |
| 17 | managed worker adopted into its own capped cgroup | `234f63e2400` | `agent/managed_worker.py` | `tests/agent/test_managed_worker_cgroup.py` |
| 18 | live failover-identity helper | `151a2108375` | `agent/failover_state.py` | `tests/agent/test_failover_state.py`, `test_session_route_view.py`, `tests/gateway/test_completion_delivery.py` |
| 19 | child model label in completion notices | `cdedcb9aeb4` | `agent/completion_notices/rendering.py` | `tests/gateway/test_child_notice_profile_admission.py`, new `tests/agent/test_completion_notice_model_label.py` |
| 20 | session route while a fallback carries the turn | `13c53f9903a` | `agent/voice_turn_route.py` | `tests/agent/test_voice_turn_route.py`, `test_session_route_view.py` |
| 21 | compact duration unit from the rounded value | `7f95ff4553e` | `agent/usage_pricing.py` | `tests/hermes_cli/test_statusbar_timer_rollover.py`, `tests/agent/test_usage_pricing.py` |
| 22 | thinking-only re-prompt escalation + native replay carriers | `48d16b60850` | `agent/turn_empty_response.py` | `tests/agent/test_thinking_only_steer.py` |
| 23 | stop/supersede interrupt-reason constants | `bf0d26744cd` | `agent/interrupt_control.py` | `tests/agent/test_interrupt_issuer_attribution.py`, `test_interrupt_propagation.py` |
| 24 | interrupted-turn boundary copy (part 1 of 2) | `dab244b4f30` | `agent/turn_failure_copy.py` | `tests/acp_adapter/test_failed_turn_closure.py`, `tests/gateway/test_restart_interrupt_notice.py` |
| 25 | interrupt cause on the result + boundary copy call site | `5d91b8a4f4b` | `agent/conversation_loop.py`, `agent/turn_finalizer.py` | `test_failed_turn_closure.py`, `tests/agent/test_turn_finalizer_interrupt_alternation.py` |
| 26 | memory-recall status line gated per surface | `96801fc6b66` | `agent/display.py`, `agent/turn_context.py`, `gateway/display_config.py`, `gateway/run_turn.py` | `tests/gateway/test_display_config.py`, `tests/agent/test_turn_context.py` |

## Deviations and known gaps

Recorded by this pass, not silently changed:

1. **`turn_truncation.py` refusal per-site guards dropped — per the unit's own `action`.** The unit
   text says the ONE central veto in `try_activate_fallback` makes v1.0.0's `_content_filter_fallback`
   and `handle_content_policy_refusal` fall through, "so the fork's per-site guards … are NOT needed
   (drop them)". Commit `3959300b62b` put the veto in; the per-site guards are absent by design.
   User-visible difference: `_content_filter_fallback` still prints "No fallback provider configured
   — retrying with same provider" when the veto declines, which is misleading copy (no provider
   switch happened, and there may well be a fallback configured). Cosmetic; not fixed here because
   the copy lives in a hunk the unit told the porter to drop.
2. **`turn_failure_copy` boundary copy is trimmed vs the unit title (FLAG).** The unit lists
   `interrupt_issuer_from_exit_reason`, `failed_turn_notice(interrupted=, turn_exit_reason=,
   interrupt_reason=)` and the supersede wording. The branch has `turn_ran_tools`,
   `interrupted_turn_notice(interrupt_reason=)`, `failed_turn_notice(interrupted=,
   interrupt_reason=)`; `interrupt_issuer_from_exit_reason` is absent and both `turn_exit_reason=`
   plumbing and the supersede branch are absent. `tests/acp_adapter/test_failed_turn_closure.py`
   pins the trim explicitly ("the fork's per-issuer wording fired 0 times in 6 days"). Consequence:
   a turn superseded by the user's next message gets *"This turn was stopped … Send the message again
   to get one."* instead of *"stopped by your next message … so this request has no answer"* — i.e.
   it advises a resend of the message that is already running. The fix is ~35 lines in
   `turn_failure_copy.py` + `turn_exit_reason=result.get("turn_exit_reason")` at
   `conversation_loop.py:1988` + rewriting the two assertions. Left unchanged because the passing
   test documents it as a deliberate trim; the merge owner should confirm.
3. **`SUPERSEDE_INTERRUPT_REASON` is defined but unreferenced** on this branch — the fork's only
   importer is the supersede branch in `turn_failure_copy.interrupted_turn_notice`, which is the trim
   in (2). Harmless; it keeps the module's public surface matching the fork.
4. **Notice chain is inert until the gateway callers land.** On this branch nothing in
   `gateway/` calls `push_notice`/`withdraw_notice`; the S5 slice owns those call sites (see below).
   The four commits are therefore seam + tests only, by design.
5. **Files changed outside S1's declared file set** (by the earlier pass; this pass changed none):
   - `session_rules/turns.py` — S5's KEEP unit (`_turn_contract_nudge` scaffold flag); S1's nudge
     rows need the flag or compaction treats them as real user text. Merge owner: keep S5's version
     if both slices touch it.
   - `gateway/display_config.py`, `gateway/run_turn.py` — S5's PLUGIN units
     (`memory_recall_indicator`), carried in `96801fc6b66` together with S1's `agent/display.py`
     switch. S5 must not re-add them twice.
   - `hermes_cli/config.py`, `hermes_cli/config_providers.py` — the per-provider
     `request_class_header` reader (S6/CONFIG territory; commit `f1a3b9af780` is S1's but the files
     are not in S1's `files` list). Merge owner: reconcile against S6's config work.

## Unported

- **KEEP units: none.**
- **PLUGIN units (S1) are not part of this pass** and are not installed in core. They are:
  `agent/hot_tier_audit.py`; `agent/fork/silence_guard.py` (+ its three wiring units: `_TURN_STATE`
  counters, `turn_iteration_prep` call, `turn_context` resets, `turn_response_intake` round counter,
  `turn_finalizer` warning); the identical-failure circuit breaker
  (`turn_recovery_autorecover.py` / `turn_retry_state.py` / `turn_api_error.py`); `agent/estop.py`
  restart-token sentinel; `agent/fork/skill_recall.py`; `agent/fork/consult_nudge.py`;
  `agent/curator_backup.py` + `agent/curator.py` hot-tier tail; `agent/turn_usage.py` +
  `agent/runtime_session_store.py` (`api.calls`); `image_routing.py` 4 MB ceiling;
  `agent/retry_utils.py` reset grammar; `run_agent.py` memory session/turn hooks;
  `agent/tool_executor.py` reminder hints; `agent/chat_completion_helpers.py` C5b max_tokens
  fallback; `conversation_compression.py` pre-compress memory hook. Some have directories under
  `~/sandbox/v1.0.0/plugins-out/` (`consult`, `skill-pitfalls`, `memory-extraction`,
  `content-filter-scrub`, `api-call-telemetry`, …), which are shared with other slices; this pass did
  not audit S1's plugin set — the merge owner must confirm it against `plugins-out/`.
- **RETIRE units**: ignored by instruction (the brief's rule 11), e.g.
  `turn_failure_copy` part 2, `turn_context` replacements 1/2/4, `usage_preflight`, silence-guard
  *core* wiring, `conversation_compression_scaffolding` (partly carried by `fe63ec040a6`).

## Cross-slice

### S1 expects from other slices

| Expectation | Owner | Why |
|---|---|---|
| `gateway/session_automation.hand_completion_midturn` / `_deliver_notice` / `_withdraw_ticket` calling `agent.push_notice(...)`, `agent.withdraw_notice(...)` and reading `_drain_pending_notices` | **S5** | The chain's only producer. Without it the notice seam has no caller. |
| `tests/gateway/test_completion_midturn_handoff.py` and the `push_notice` cases in `tests/gateway/test_prompt_queued_transfer.py` | **S5** | They exercise S5's handoff through this seam; they cannot run on `port-S1` (no callers here, `hand_completion_midturn` absent). |
| `kanban_complete(settlement=, subject=)` schema, the deferred/landed classification, and `hermes kanban unsettled` | **S4** | S1 ships only the worker guidance bullet (`1059af46695`); it is a lie until S4's schema lands. |
| `hermes_cli/worker_cgroup.py` (`adopt_worker_cgroup`) | **S4** | `agent/managed_worker._adopt_worker_cgroup()` (S1, `234f63e2400`) imports it lazily; without it workers log "worker cgroup: NOT isolated" and stay charged to the spawning unit. |
| `agent/estop.py` restart-token API (`engage(restart_token=)`, `engaged_sentinel()`, `clear_completed_restart()`) | **S1 PLUGIN** (installed separately) | S5's boot-lift unit (`gateway/run_bootstrap.py`) calls `clear_completed_restart`; the v1.0.0 base `agent/estop.py` only has `is_engaged`/`engage(reason)`. If the plugin is not installed, S5's boot lift must degrade, not ImportError. |
| `agent.silence_guard.*` config + counters | **S1 PLUGIN** | The core `turn_iteration_prep`/`turn_context`/`turn_finalizer` hooks are PLUGIN units, not on this branch; core turns simply have no silence guard. |
| `agent.turn_recovery_autorecover` identical-failure breaker | **S1 PLUGIN** | Consumer of `_auto_recovery_identical_failure_limit` (unit 6 above); inert without it. |
| `agent/display.set_memory_indicator` / `memory_indicator_enabled` + gateway setter | **S1 core (present)** / **S5 (gateway)** | `96801fc6b66` landed both halves on this branch; S5's copy must not duplicate the gateway half. |

### S1 provides to other slices

- `agent.push_notice(text, display_kind=, display_metadata=, ticket=)`, `_drain_pending_notices()`,
  `withdraw_notice(ticket)`, `requeue_drained_notices`, and the pre-API drain in
  `prepare_iteration` — the mid-turn handoff seam S5's `session_queued_controls` guards with
  `callable(getattr(agent, 'push_notice', None))`.
- `agent.prompt_builder.notice_user_row(text, display_kind, display_metadata=None)`.
- `agent.interrupt_control.STOP_INTERRUPT_REASON` / `SUPERSEDE_INTERRUPT_REASON` (consumed by
  `agent/turn_failure_copy.py`, and by S5's gateway writer through `failed_turn_notice`).
- `agent/end_turn.register_end_turn` + `clear_end_turn` + the turn-close decision table.
- `agent.failover_state.resolve_effective_model` / `effective_model_fields` / `format_model_label`
  for display surfaces (S3's roster work reads them).
- `agent.managed_worker._adopt_worker_cgroup()` — needs S4's `hermes_cli/worker_cgroup.py`.

### Known merge hazards

- `agent/prompt_builder.py` is touched by S1 three times (`lazy_listing`, `notice_user_row`, the
  Settlement bullet). Merge by hand, not by file.
- `agent/agent_init.py` likewise (`register_end_turn`, `_CONTROL_STATE` notice slots, the
  auto-recovery read).
- `agent/turn_iteration_prep.py`: S1 owns the notice drain; S1's PLUGIN silence-guard call sits in
  the same region of the fork's file — whoever installs that plugin must add it *after* the notice
  drain, as the fork does.
- `session_rules/turns.py`, `gateway/display_config.py`, `gateway/run_turn.py`,
  `hermes_cli/config.py`, `hermes_cli/config_providers.py` are S5/S6 files already modified on this
  branch (see "Files changed outside S1's declared file set").

## Config keys for cutover

| Key | Default | Notes |
|---|---|---|
| `agent.auto_recovery_identical_failure_limit` | `2` | Read by `fca753f7a17`; 0 disables. Key is not in `config_defaults.py` on this branch (S6 RETIRE) — set it only if the breaker plugin is installed. |
| `skills.lazy_listing` | `false` | Opt-in; when true the per-skill index is replaced by the `skills_list` pointer prompt. |
| `custom_providers[*].request_class_header` | unset | Opt-in per-route header name (e.g. `X-MLX-Class`); no header is sent unless set. |
| `agent.auto_recovery_cycles` | `5` | Existing key; unchanged by this slice. |
| `fallback.on_policy_refusal` | `false` | Reader ships in core (`8648ac6e050`); the key itself is S6's config_defaults unit. Default keeps a safety refusal on the chosen provider. |
| `display.platforms.<p>.memory_recall_indicator` | `true` | Gateway half is S5's; false stops the per-turn 🧠 status line on chat surfaces. |
