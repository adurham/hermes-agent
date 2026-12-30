# This tree

Hermes Agent **v1.0.5** (upstream `e84079c3952`, merged from `v1.0.4`) plus a small, audited surface
of local changes. Every local change was re-applied onto the pure tag from the previous fork, one unit per
commit, with its tests; nothing was carried over merely because it existed.

- **Upstream**: `NousResearch/hermes-agent` at `v1.0.5` (`e84079c3952`). `git log v1.0.5..main` is the local surface.
- **Previous fork**: `git tag pre-v1.0-main` (`734e764abad`). It is an ancestor of `main` via
  `git merge -s ours`, so `hermes update` fast-forwards and future upstream merges get `v1.0.0` as
  their merge base. The tag exists for rollback and for `git log v1.0.0..pre-v1.0-main`, which is
  the inventory the audit classified.
- **Audit trail**: `NOTES-S1..S8.md` at this root — per slice: the units kept, the commit that
  carries each, the tests that ran, deviations from the audit's action, and the config keys to set.
  The full manifest (every fork hunk, KEEP/RETIRE/PLUGIN/ADOPT verdict and why) lives in
  `~/sandbox/v1.0.0/audit/` on the workstation.

## Log (newest first)

Newest entry on top. Each entry records what broke, why, what fixed it, the evidence it worked, and
what is still not true.

### 2026-12-30 — a done close waiting on dispatched background work is no longer refused; bounce summaries stay out of the transcript

- **Symptom**: desktop chat `local-0e06a0154b4c4caf25752a5d5c41e02bb9ae378a9ff9db356a08d74ba3f9529e` ("Get root on Samsung", 13:47 CST, `deepseek-v4.1-flash:1214`): one turn answered the operator three times — "Both follow-ups are running…" (the bulleted summary), "Background work outstanding on both TVs (deferred, agent-owned)…", then the last and shortest "Both subagents are confirmed running… Nothing further I can act on in this turn". The desktop work fold showed only the last one until the caret was opened; the first two repeated the same summary and cost two extra API calls (#40–42: in 155,831 / 156,340 / 159,599, out 222 / 459 / 192), a `delegate_task(action="list")` round and two re-written `end_turn` summaries. The turn's own `end_turn(status="done")` had already carried the richest summary at 13:47:05, before the judge refused it.
- **Cause**: (1) the done-claim judge refused `end_turn(status="done", summary="… I'll report when they finish.")` — two background subagents already dispatched, nothing actionable in this turn — quoting "I'll report when they finish." as a plan to act next; the judge prompt listed user work, approval, credentials, access and external events as legitimate `done` but never named work already dispatched to a background subagent or job. (2) The refusal's own nudge offered "Stopping with work left: close deferred with owner=agent items." — a trap: `deferred` with owner=agent items is WORK_OPEN in `close_verdict`, so it bounced back as CONTINUE ("Act on item 1 now … with a real tool call"); the model had nothing to act on, ran `delegate_task list` to satisfy the demand, and re-closed `done` (the once-per-turn refusal was spent, so accepted). (3) Each refused close appends its `render_summary` as an assistant row (`final_msg`) that was persisted like a real reply — three assistant texts in one turn, the first two then folded as notes by the desktop's `turn-work-fold`.
- **Fix**: `agent/done_claim_stop.py`: the judge prompt now states already-dispatched background subagent/job work is not work the agent could do now (a result that arrives later on its own is an external event; "I'll report when it finishes" is waiting) and the `done` list names that case; `done_claim_nudge` replaces the `deferred` option with "Already dispatched to a background subagent or job …: close blocked with a blocker naming it." `agent/turn_final_response_contract.py`: the DONE_CLAIM_UNMET / CONTINUE / IDLE hand-back summary rows now carry `_turn_contract_nudge` (the flag the REJECT draft already had), so persistence skips the interim summaries while `_emit_interim_assistant_message` still shows them live, and the delivered close is the turn's only durable text row.
- **Evidence**: replayed the fallback judge model that gave the incident verdict (`openuncensored qwen4-35b-a3b-uncensored`, temp 0) over the real REQUEST + CLOSE: old prompt → `{"verdict":"continue","evidence":"I'll report when they finish."}`; new prompt → `{"verdict":"done", …}`. Same replay over the 2026-12-16 fixture and a "Next I'll load it on the console and check dmesg." close still returns `continue`; legit done / question / user-wait closes stay `done`. Tests: `tests/agent/test_done_claim_stop.py` (judge-prompt wording; nudge background exit and no deferred option; hand-back summary row ephemeral) and `tests/agent/test_turn_contract.py` (CONTINUE and IDLE summary rows ephemeral) — those 4 assertions fail on the pre-fix tree (stash check) and pass after: `tests/agent/test_done_claim_stop.py tests/agent/test_turn_contract.py tests/agent/test_turn_contract_scaffolding.py` → 95 passed.
- **Still not true**: the judge fix is a prompt change — another judge model could still read a "report when they finish" line as open work; the nudge edit only changes the refusal text (`close_verdict` is unchanged); the running gateway keeps the old modules until the next `hermes update`; the desktop still folds a turn's earlier prose into "Worked for …", so a turn that legitimately bounces before its final close shows only the final text after a reload — the earlier summary survives only as live interim commentary.

### 2026-12-30 — sandboxed gate dies on the test-env lease (EROFS) — the real reason v1.1.2 kept failing

- **Symptom**: v1.1.2 gate attempts with base 99f615e ended `gate: FAILED` with every visible stage green (pre-push ok, static-checks OK, candidate-guards OK); a faithful replay of the driver's bwrap gate on the staging clone showed the contract gate aborting before pytest: `OSError: [Errno 30] Read-only file system: /home/adam.durham/.hermes/installs/test-environments/gen-ab760…​.lease`.
- **Cause**: `scripts/run_tests_parallel.py::_prepare_process` calls `pm.operations.hold_generation(Path(sys.prefix))`, which opens `<generation>.lease` beside the pooled generation dir for a shared flock. The sync gate's bwrap sandbox binds the pooled env read-only, so the lease open raises EROFS and the contract gate dies; the overlay retry hits the same crash. (The judge's scripts are the base's, so the fix must live on fork main.)
- **Fix**: `scripts/run_tests_parallel.py` catches `OSError` from `hold_generation` and treats `errno.EROFS` as "no lease needed" (a read-only environment cannot be reclaimed mid-run); other OSErrors re-raise.
- **Evidence**: the real driver gate after the edit (base 8f12aa9, deployed manifest f5578bf559ff) ran clean: contract gate passed via the overlay retry, pre-push ok, static-checks OK, candidate-guards OK, gate: OK — landed v1.1.2 at 2776c283674f (2026-12-30T16:28Z).
- **Still not true**: the gate sandbox still binds the pool ro, so a non-EROFS permission error would still fail loudly; the lease skip is only for read-only mounts.

### 2026-12-30 — gate judge: renamed-away files and the shims allowlist

- **Symptom**: v1.1.2's second landing attempt failed the pinned judge pre-push on `shims` only — `agent/context_breakdown.py:158` / `agent/conversation_compression_telemetry.py:17` (old module names) and `agent/compaction/_engine_bindings.py:47` (`hermes_state`) — while the merged tree's own guards passed.
- **Cause**: two judge-vs-merged mismatches. (1) gate.sh builds the judge from the base tree and overlays `git diff --diff-filter=ACMRT base merged`; with git's rename detection on, a renamed file is reported as `R` and `--name-only` prints only its new path, so the deletion pass never removed the old path — the judge kept pre-merge files (`agent/context_breakdown.py`, `agent/conversation_compression_telemetry.py`, ...) that v1.1.2 renamed into `agent/compaction/` and base's shim guard flagged their stale imports. (2) The judge runs the base's `scripts/move/generate_shims.py`, whose `COMPAT_ONLY_ALLOWED_SITES` still names only `agent/conversation_compression.py`; the release's own updated guard moves that entry to `agent/compaction/_engine_bindings.py`.
- **Fix**: `scripts/fork/upstream_sync/gate.sh` passes `--no-renames` to the judge's two `git diff --name-only` calls (renames become A + D); `scripts/move/generate_shims.py` keeps the base's `agent/conversation_compression.py` entry and adds `("agent/compaction/_engine_bindings.py", "hermes_state")` (the merged tree takes the release's version of the file; the fork-main edit forces a conflict there so the resolution supplies the file).
- **Evidence**: the sandboxed gate replay after the shims allowlist edit cleared shims and health; the one remaining abort was the test-env lease (next entry). Final gate: OK and v1.1.2 landed at 2776c283674f.
- **Still not true**: the judge still runs base's other guard scripts; a release that changes a guard's own allowlist needs the same fork-main superset treatment.

### 2026-12-30 — a lost Hermes Mobile turn settles like a chat turn; a typed `/discard` works in local chats

- **Symptom**: mobile messages stopped being answered after the 07:03 gateway SEGFAULT. Two default-profile local sessions (`local-f5b1c3f3…`, `local-8530b91a…`) stayed fenced `unknown_execution`; the iPhone app's messages queued behind the lost turn forever and the phone showed only "Working…". The notice tells the chat to send `/discard`, which the closed-source iPhone app cannot send.
- **Cause**: `gateway/session_unattended_unknown.py` treated only `native_text_v1` envelopes (Telegram/Discord/…) as self-settling chat turns; every local submit kept the pause because Desktop/TUI show Retry/Discard beside a lost turn. Hermes Mobile submits through the same local `prompt.submit` path with payload `{text, surface_v1: {client: {kind: mobile}}}` (no `cli_turn_v1`), so one crashed turn froze its chat. Fable 5.2 consult (2026-12-30) ruled: ship the typed `/discard` acceptance and make holding the pause an explicit client opt-in keyed on the turn envelope, not the self-declared client label (which `gateway/session_client.py` documents as attribution only).
- **Fix**: (1) `session_unattended_unknown.py::is_chat_message` also settles a local viewer turn with no lost-turn controls (`_local_turn_without_controls`: text payload, none of `cli_turn_v1` / `api_turn_v1` / `local_automation_v1` / `kanban_card_v1`; hosted rooms excluded): the lost turn resolves `interrupted`, the transcript gets the existing lost-turn notice, and the queue runs. Desktop/TUI turns (every submit commits `cli_turn_v1` via `clarify_batch`) keep the pause; HTTP run API rows (`api_turn_v1`) keep `/v1/runs/{id}/resolve-unknown`; `payload.unattended` rows count as unattended. `_tell_chat` skips the adapter-notice path for local rows (the committed transcript notice is the notice). (2) A bare `/discard` typed in a local chat works: `SessionControls.submit` intercepts an exact human `/discard` submit, resolves through `resolve_unknown_as_owner` with the notice and returns the resolved admission's receipt; the text is never admitted as a turn, and with no lost turn it refuses `invalid_params` "nothing to discard". `slash.exec /discard` resolves the same way for local sessions (before the idle/busy split, any execution state); regenerated `apps/docs/.../gateway-command-parity.md` (`/discard` slash.exec refused → control, 27 control / 18 read / 46 refused) and `apps/shared/src/slash-exec-verdicts.json`.
- **Evidence**: new `tests/gateway/test_local_lost_turn_without_controls.py` (5 tests: mobile lost turn settles on the next message, queue runs + transcript notice; Desktop keeps the pause; typed `/discard` resolves + never admitted; nothing-to-discard refused; `slash.exec /discard`). Pause fixtures updated to stamp Desktop `cli_turn_v1`: `test_lost_chat_turn_settles.py`, `test_unknown_automation_settles.py`, `test_authority_pause_recovery.py`, `test_viewer_close_lifecycle.py`. Suites: 10 files / 38 passed and 5 files / 37 passed (local lost turn, lost-chat settles, session_commands, prompt queued controls, canonical desktop metadata, messaging discard reach, unknown receipt boundaries, native redelivery, api unknown resolution, slash-exec verdicts, command parity, authority pause recovery, viewer-close lifecycle). `test_unknown_automation_settles.py`: 10 passed, 2 failed — both failures reproduce on the clean HEAD tree (the `local_automation_v1` param and `test_automation_fenced_unknown_in_this_owner_settles_on_the_drain` assert the first claim is the automation head).
- **Still not true**: the running gateway keeps the old module until the next `hermes update`; the 2 pre-existing `test_unknown_automation_settles.py` failures; the lost-turn notice wording still says "Hermes restarted" for the managed-worker case (unchanged); a phone typing `/discard` with no lost turn gets the gateway's `invalid_params` refusal (how visible that is depends on the app's error rendering); a mobile turn batched in the same lost execution as a Desktop `cli_turn_v1` row keeps the pause (by design — a person's decision is required for that batch).

### 2026-12-30 — v1.1.2 gate bridges: fork hunks the release's refactors moved or orphaned

- **Symptom**: the first v1.1.2 landing attempt (after the ack override) failed the gate: health 3 blocking — `agent/compaction/summary.py:879 BLE001 SummaryGenerationMixin._fallback_anchors`, `agent/conversation_loop.py` 2001 > 2000 lines, `hermes_cli/kanban_db_dispatch.py` 3401 > 3400 (its value on main); typecheck (desktop) TS2304 `Cannot find name 'configRecord'` in `wiring.tsx` and TS2554 `strip-tab-handlers.ts(33,15)` expected 3 arguments; candidate-guards failed with the same pre_push findings.
- **Cause**: upstream v1.1.2 refactored three things the fork's lines hung on. (1) It moved `beginOrTapTabDrag` out of `tree-group.tsx` into a new `strip-tab-handlers.ts` calling `chrome.tabDrag?.(e, onTap)` with two arguments; the resolver's tree-group took upstream's rewritten file wholesale, dropping the fork's three-argument call (the session-tab reorder-only drag). (2) `wiring.tsx` lost the `configRecord` local and the `useHermesConfigRecord` import in upstream's rewriting, leaving the fork's one-line ⌘T call dangling. (3) `ContextCompressor._fallback_anchors` moved into `agent/compaction/summary.py` and the health ratchet no longer paired it with its base cap; `conversation_loop.py` grew past 2000 lines on upstream's own lines; the resolver's `kanban_db_dispatch.py` merge came out one line over its main value (3400).
- **Fix**: `apps/desktop/src/app/chat/use-shortcut-session-tab.ts` reads the config record itself (`useHermesConfigRecord().data?.display`), `wiring.tsx`'s fork line drops the `configRecord` argument, and `new-session-tab.test.tsx` mocks `@/app/hooks/use-config-record` and drives display through it; `agent/conversation_loop.py` line 1 carries `# health: allow FILE_LINES -- ...`. For the two upstream-new paths the fork needs content in, main carries tiny placeholder "merge anchor" files (`agent/compaction/summary.py`, `apps/desktop/src/components/pane-shell/tree/renderer/strip-tab-handlers.ts`) so git reports an add/add conflict at the merge and the release resolution supplies the real file: upstream's `summary.py` with the fork's `# health: allow BLE001` waiver on `_fallback_anchors`, and upstream's `strip-tab-handlers.ts` with the fork's three-argument `chrome.tabDrag` call (`{ groupId, strip }`). The resolution also trims one blank line from `hermes_cli/kanban_db_dispatch.py` (3400 lines).
- **Evidence**: on the edited main, desktop `pnpm run typecheck` is clean and `vitest run src/app/chat/new-session-tab.test.tsx` is 14 passed; ruff clean on the Python edits; the ack file `ack/v1.1.2__d8778557d325` stays in place (its note records why the 5 parity ids were param drift) so the land reruns the gate without another 4.5h comparison.
- **Still not true**: placeholder anchor files are scaffolding for the merge — the resolution carries their real content; fork `tabDrag` remains a three-argument contract upstream's two-argument callers do not know about unless the resolution file lands.

### 2026-12-29 — upstream sync: no age soak (the full-suite regression check is the gate); v1.1.2 merge bridges

- **Symptom**: v1.1.2's full-suite comparison had already run (42h into the clock) and the driver still reported "soaking 42.0h of 72h (patch) — waiting"; owner: "we don't/can't be soaking for 72h man".
- **Cause**: the cron wrapper ran the driver on its default soak tables (72h patch / 7d minor / 14d major); the regression gate only shortens the soak after two clean reports, so the clock — not the tests — held a resolvable release.
- **Fix**: `scripts/fork/upstream_sync/upstream_release_sync.sh` passes `--min-age-hours 0`: no age soak; a `clean` full-suite report lands, a `regression` holds. README updated. For the v1.1.2 merge specifically: (1) `agent/compaction/_scaffolding.py` added with upstream v1.1.2's content plus the fork's `_turn_contract_nudge` entry in `_SYNTHETIC_USER_FLAGS` — upstream moved that module from `agent/conversation_compression_scaffolding.py` (left as a shim), so the fork's flag line had no home in the merged tree (the merge is an add/add conflict on the new path and the resolution must carry it); (2) fork-only tests follow the release's compaction move and its strict compat finder — `tests/agent/test_turn_contract.py` imports the moved modules with an old-path fallback and passes `turn_compaction_guard` when `run_tool_round` takes it, `tests/tui_gateway/test_notification_poller_surface_filter.py` gives the rebound poller the module's own globals and the server-injected names its rewritten loop reads, `tests/test_hermes_yaml.py` spies on `_BuiltinYAML` when the release defines it; (3) `.github/workflows/stable-release.yml` and new `desktop-release-light.yml` track upstream v1.1.2 (the release's `resume.JOB_STAGE` now expects the `candidates-light` job).
- **Evidence**: on a scratch merge of v1.1.2 (base 62f45dd + tag + the ready resolution) the edited files pass: `tests/agent/test_turn_contract.py` 77 passed, `tests/tui_gateway/test_notification_poller_surface_filter.py` 2 passed, `tests/test_hermes_yaml.py` 24 passed; the same three files pass on the base tree too (101 passed). The `_scaffolding.py` bridge makes `is_user_role_scaffolding({... "_turn_contract_nudge": True})` true on the merged tree.
- **Still not true**: the driver's own default (run without the flag) still soaks; the other five v1.1.2 "missing" ids are re-parametrisation drift (compaction modules left the non-recursive `agent/*.py` scan); the fork's `.github` other than these two files still trails v1.1.2 (tests/ci failures are excused as ci_preserved).

### 2026-12-29 — a mid-turn `end_turn` reply is delivered instead of overwritten

- **Symptom**: mobile messages into a busy desktop session went unanswered. `local-115bcfdd…` ("Linux on M4 Max for LLM setup"): the operator asked "Why would I boot back to macOS?" at 00:06:44 and the only bubble that followed (00:11:40) was "Build (r24 source + rustc 1.97.1) still compiling; notification will bring it back"; at 23:32–23:37 they had to repeat "so is that a yes or no man lol" and "YOU DIDN'T FUCKING RESPOND MAN" before getting "Yes — Wi-Fi, Bluetooth and USB-A/front USB-C can be made to work." Other mid-turn replies in the same session landed fine, so the operator read it as "you aren't seeing my messages from mobile".
- **Cause**: a message sent mid-turn arrives as a `/steer`; `process_manage wait` is released ("Respond to the user now") and the model answers by calling `end_turn(status="done"|"deferred", summary=…, open_items=…)` — then keeps calling tools (wait again) instead of ending on text. The turn-close contract is only judged at a text-only ending (`finish_text_response` → `apply_turn_contract`), so the payload sat on the agent and the next `end_turn` overwrote it: 5 `end_turn` payloads in that session, 11 across the night's `agent.log`, were overwritten or left unjudged. When the model also wrote the same text as message content (23:54) it was emitted as interim commentary and the operator saw it — which is why it was intermittent.
- **Fix**: `agent/turn_final_response_contract.py::apply_mid_turn_close` judges a pending `end_turn` payload at the end of the tool round that emitted it (called from `agent/turn_tool_round.py` before the next API call). A STOP close is the turn's reply (`final_response`; the loop breaks with `text_response(finish_reason=stop)`); a WORK_OPEN close takes the ordinary CONTINUE hand-back (summary row + numbered nudge) and emits its summary as interim commentary (`_emit_interim_assistant_message`) so the operator reads the answer now.
- **Evidence**: new `TestMidTurnClose` (3 tests) and `TestMidTurnCloseWiring` (2 tests driving the real `run_tool_round`) in `tests/agent/test_turn_contract.py`; that file 77 passed. Related suite — `test_turn_contract_scaffolding`, `test_guardrail_sidecar_prune`, `test_provider_id_mint_normalization`, `test_done_claim_stop`, `test_steer`, `test_steer_interrupted_tool_drain`, `test_steer_soft_interrupt_abort` — 111 passed.
- **Still not true**: the running gateway keeps the old module until the next `hermes update`; a model that neither calls `end_turn` nor writes text still says nothing (nothing to deliver); when the model writes the summary as message content too (23:54 case) the operator gets the interim summary and then the content message — the texts differ by the "Open:" list so the dedup does not merge them.

### 2026-12-27 — Fallback notice: same-route retries stay quiet, named entries print their own name

- **Symptom**: a transient timeout to ollama.com printed `⚠️ Model fallback: deepseek-v4.1-flash:1214 via custom could not respond (request timeout: Connection error.); using deepseek-v4.1-flash:1214 via ollama-cloud-team.` — both halves were the same route (the first `fallback_providers` entry repeats the primary model on the same endpoint), and the configured named entry printed as `custom`.
- **Cause**: `try_activate_fallback` built the notice unconditionally from `old_provider = agent.provider`, which is the runtime billing-class label `custom` for every named `providers:` entry, and never compared the candidate route with the failed route. Wording reviewed with a Fable 5.2 guarded consult: show the notice only when the answering route actually changes, and name the entry, not the billing class.
- **Fix**: `agent/chat_completion_helpers.py` compares the bound fallback route with the failed route (model + normalized `base_url`, via `hermes_cli.route_identity.normalize_route_base_url`). Same route → log-only silent retry: no chat notice, and no `_provider_fallback_active` / `_provider_fallback_route` provenance (so no "Primary model restored" line follows). Different route → the notice keeps its template but the old side goes through `hermes_cli.fallback_config.effective_runtime_provider`, printing the entry's `requested_provider` (e.g. `ollama-cloud-team`) instead of `custom`.
- **Evidence**: new `tests/agent/test_fallback_notice_route_identity.py` (2 tests, both red on the base tree and passing with the change); related fallback suite `scripts/run_tests.sh` 9 files / 87 tests pass.
- **Still not true**: the init-time `⚠️ Provider fallback:` line (`pre_agent_fallback_notice`) is unchanged — its callers pass provider names, not the runtime label.

### 2026-12-27 — Foreman overlay 0008: a single-branch push read the whole history when main shares none

- **Symptom**: pushing the hardwared fix to `adurham/sunnypilot` `dev` (`git push adurham <sha>:refs/heads/dev`)
  showed Adam a "Foreman could not inspect `git push` ... `git diff` timed out — approve only if you have checked
  the change yourself" card; every `dev` push and every new `rollback/...` ref push in the prebuilt `push-wt`
  clone did the same (18 s budget → approval; the rollback push took 95.9 s end to end).
- **Cause**: the single-branch path asked only `head@{upstream}`. A sha has no upstream, and a branch without
  `branch.<name>.remote` has none either; `repo.base_ref(head)` then found no merge-base with `main` (prebuilt
  `dev` commits are fresh trees with no history in common with the source line), so `detector.scan_range(None,
  head)` read the whole 96-commit history against the empty tree: `git diff -M` 74 MB / 3,932 paths (the correct
  `f66421e975..e2dea0e09` is 928 bytes), `git log -p --cc` also hit a missing alternate object. The multi-branch
  path (0004) already resolved each plan's `refs/remotes/<remote>/<dst>` tip; the single path never did.
- **Fix**: `scripts/fork/foreman_overlay/0008-single-branch-push-reads-its-remote-tip.patch`. `gate._push_report`
  resolves the single branch plan's destination tip and reads `tip..head` when it is an ancestor (a tip equal to
  the head publishes nothing); only when the destination is certain (explicit `src:dst`, or plain branch name
  with `push.default` simple/current and no `remote.<name>.push`/`.mirror`). `gate._already_on_remote` supplies
  the base `base_ref` cannot name: the newest remote-tracking branch of that remote already contained in the head
  (so a new branch at an already-pushed commit is empty, and above it reads only what it adds). Same fallback in
  the multi-branch path.
- **Evidence**: on a copy of the real `push-wt` at the failing state, the screenshot command 18 s → 0.24 s and
  `None` (clean); rollback-ref push 95.9 s → 0.40 s `None`; `32b24b4efe:dev` 0.25 s `None`. 4 new tests in
  `tests/test_gate.py` (`PushToTheChannelTheRemoteTracks`) fail on the old tree (old code blocked the clean push
  on an already-published skip marker and returned clean for a dropped test) and pass with the patch;
  `test_gate` + `test_many_branches` + `test_detector` 242 passed; `test_pipeline` + `test_sarif_gate` +
  `test_sarif` 114 passed.
- **Still not true**: a push of a genuinely unreferenced prebuilt history (no base-branch merge-base and no
  remote-tracking ancestor) still reads whole and can meet the 18 s budget; `push.default=upstream/tracking` with
  a plain branch name still reads from upstream as before (deliberate: that setting sends the branch elsewhere).
  The installed plugin carries the overlay after `apply.sh`; the running gateway reloads it with
  `reload-plugins` and old processes keep the old module until their next reload.

### 2026-12-25 — queued messages in some desktop chats lost Steer and Edit; fork-only test failures

- **Symptom**: no Steer/Edit on a queued message in a desktop chat whose row has no binding receipt
  (15 of 91 recent ones).
- **Cause**: the v1.0.8 merge put upstream's binding lookup, which stops when there is none, in front
  of the fork's creating-surface check. The fork's own tests had been red since.
- **Fix**: the creating surface counts when no binding names one; rows that get no verb are ruled out
  before any store read (upstream's order), which the loop guard needed.
- **Also cleared**: the other fork-only failures that were real (two test files that hung on the idle
  reaper, untranslated kanban ping, undocumented settings, a stale contract, small merge drift).
- **Expected to stay red against plain upstream**: tests of CI config (own `.github`), of strict
  first-in order (people jump ahead of wakes), the 10 s connect cap's request snapshots, stubs that
  do not take `order=`, the uncharged restart of a kanban attempt, and the parsed-config cache.

### 2026-12-25 — a message queued behind a background result looped the drain forever

- **Symptom**: a background job's unread result and then a person's message queued during a turn:
  at the turn boundary `_drain` re-claimed forever and the message never ran.
- **Cause**: the people-before-wakes order (in since the v1.0.8 merge) lets the head carry a higher
  `seq` than its batch followers, but `claim_session_input` asked for followers with `seq > head`.
- **Fix**: the followers are the queued rows right after the head in claim order.
- **Evidence**: the new parity test and upstream's `already_read[False-True]`, both red before.

### 2026-12-25 (evening) — the next release would have stuck: environments, time budget, a flaky test

- **Symptom**: v1.1.1 landed with an ack, and its still-running comparison lost the base interpreter
  mid-run (2446 of 9613 base files never started) and then ran out of its 9000 s budget: no verdict.
  The first install rolled back and blacklisted the release over one 2 s-lease contract test.
- **Cause**: the comparison and the gate borrowed an interpreter from the staging checkout's
  `test-environment/`. pm now pools generations in `installs/test-environments/` and retires the old
  per-checkout ones when anything provisions there, so none is left. The land's cron worker was also
  OOM-killed at its 4 GiB cap in the gate's type check.
- **Fix**: the comparison builds the base environment in its own clone (`base_testenv`); the gate
  builds one when the checkout has none; the comparison sandbox's HOME is outside `~/.hermes` (the
  suite's real-home guard failed hundreds of tests on both sides, hiding them); the suite budget is 14400 s; the deployer retries a failed
  test in `hermes update` (3 tries) instead of rejecting at once. The cron wrapper
  `upstream_release_sync.sh` runs the driver in a 24 GiB scope; it is tracked beside the driver and
  `deploy.sh` installs it. A rollback's restart line says why it failed (its 180 s wait timing out
  read as a bare `rc=127`).
- **Evidence**: the new tests; the 18:00 sync run succeeded inside the new scope. No comparison or
  gate has run on these fixes yet; the next release is the first.
- **Still not true**: the judge's base pins still need a per-release bridge when upstream moves
  `scripts/` or package lists.

### 2026-12-25 — v1.1.1 pre-merge bridge; the sync's sandboxes and step limits fit a minor release

- **Symptom**: rehearsals of the v1.1.1 landing gate got no test interpreter, then failed on a
  missing `withIncremental` export, on the package `hermes_sdk` and on a 300 s step limit. The
  regression check uses the same environment steps.
- **Cause**: upstream's pm builds test environments in a shared pool,
  `installs/test-environments/`, which the provisioning sandbox did not bind; the gate and suite
  sandboxes picked the install to bind from `Path(python).resolve()`, which follows a venv's python
  symlink into `~/.hermes/tools`; the judge pins `scripts/` and `pyproject.toml` to the base while
  the release's app code needs both newer; the hook's per-step limits are sized for one push.
- **Fix**: the pool is bound; both sandboxes use `os.path.abspath`; `patient_pre_push.py` runs the
  gate's hook with four times the limits; `scripts/build/run-tsrs.mjs` is upstream's v1.1.1 copy
  and `pyproject.toml` lists `hermes_sdk` (the fork never changed either file).
- **Evidence**: the new tests fail without the fixes; a full gate rehearsal on these changes and the
  v1.1.1 resolution (four lines of it fixed by hand for ruff, health and oxlint) ended `gate: OK`,
  with the contract retry after the known `test_coordination` lease flake.
- **Still not true**: `test_python_for` and `gate_env` still glob the per-checkout
  `test-environment/*/venv`, so a base environment built in pm's pooled layout would not be found
  on the next release. The bridge is per release.

### 2026-12-25 — the upstream sync's Foreman scan keeps its findings again

- **Symptom**: the gate's `foreman scan` could not fail whenever `--upstream-tag` was passed, which
  `gate.sh` always does.
- **Cause**: `foreman_scan.py` filtered on `f.path`; `foreman.detector.Finding` calls it `file`, so
  every finding read as an empty path outside the fork's files and was dropped. The canary checks
  the detector, not this filter.
- **Fix**: read `f.file` and `f.message` as plain attributes, so a renamed field crashes the gate.
- **Evidence**: the new test fails without the fix; with it, the scan is clean on the landed v1.0.8
  merge and on a scratch v1.1.1 merge (266 findings on the latter without the tag filter).
- **Still not true**: releases v1.0.6 and v1.0.8 landed with the scan unable to block; only v1.0.8
  was re-scanned here.

### 2026-12-25 — upstream sync reseeds a lockfile that git merged cleanly but broke

- **Symptom**: the v1.1.0 and v1.1.1 regression checks ended `provision_error` seconds after
  starting (`ERR_PNPM_LOCKFILE_MISSING_DEPENDENCY`), so neither release could have landed.
- **Cause**: `pnpm-lock.yaml` merged without a conflict but with dangling entries.
  `reconcile_lockfile` only seeds from the tag for a conflicted lockfile; otherwise it regenerated
  in place, and pnpm refuses to read the broken file.
- **Fix**: `scripts/fork/upstream_sync/provision.py` falls back to the conflicted-file path (tag's
  lockfile, regenerated against the merged manifests) when in-place regeneration fails.
- **Evidence**: in a scratch clone the v1.1.1 merge failed with the old code and built with the new
  one; `provision_pnpm` on that tree returned ok; the new test fails without the fix.
- **Still not true**: no full-suite result for v1.1.1 yet.

### 2026-12-24 — background review walks `auxiliary.background_review.fallback_chain` on a refused/failed route

- **Symptom**: with the local exo cluster holding its machines and refusing `qwen4-if-loaded`
  with HTTP 503 immediately, `background_review` retried for ~34 s and the review was lost, while
  every other auxiliary helper moved to its cloud fallback in ~0.2 s.
- **Cause**: the review fork is a full `AIAgent`, not an `auxiliary_client` call, and
  `_resolve_review_runtime` / `build_cache_parity_fork` never read the task's `fallback_chain`
  or passed one to the fork; a request failure exhausted the agent retry loop and ended the
  review instead of switching route.
- **Fix**: `agent/background_review.py` reads `auxiliary.background_review.fallback_chain`
  (same `provider`/`model`/optional `base_url`/`api_key`/`key_env` entries as other aux tasks,
  normalized by `get_fallback_chain`), passes valid entries as the fork's `fallback_model` chain,
  spends one attempt on the primary route when a chain is configured (restoring the normal retry
  budget once a backup is bound) so a refusing primary fails over at once, and uses the first
  resolvable chain entry when the primary task route cannot be resolved at all. Fallback
  activates inside the same turn (main-agent `try_activate_fallback`), so memory/skill writes
  already made are never replayed. No chain configured → no `fallback_model`, retry cap
  untouched. Upstream main does not handle this yet (#93592 open; #93664 closed unmerged,
  #79750 open); its contributor branch `2dff7a5224` also inherits parent/main fallback with no
  declared chain, which this fork deliberately leaves out to keep no-chain behaviour unchanged.
- **Evidence**: `tests/agent/test_background_review_fallback.py` (12 tests: chain passed/filtered
  only when configured, no-chain unchanged, resolution-time fallback, 503 from primary continues
  on the backup route, transient 503 on the backup keeps normal retries, resolution-fallback
  primary keeps retries and skips itself, multi-entry order, healthy primary never touches
  backup, keyless provider credential, memory write before a 503 is not repeated and the backup
  request carries the tool result); 103 related background-review tests pass, ruff and pre-push
  guards clean.
- **Still not true**: the running desktop-serve/gateway processes still hold the pre-change
  module until restarted (config already has the chain; no config change was made). A primary
  that resolves but whose failure is not a fallback-eligible class still ends as before, and a
  chain whose entries also fail leaves the review failed.

### 2026-12-21 — Foreman overlay 0007: a commit message can mark a skip inside a patch file (prepared, not active)

- **Symptom**: a commit that added four reviewed `.patch` files was refused for 14 `test-skipped` findings in their
  text, and `/foreman allow` had no id for any of them.
- **Cause**: a line finding is marked only by `foreman:allow` on the added line, and in a patch file that changes the
  patch. The commit-message line `foreman:allow <path>: <reason>` covered deleted, moved and check files only.
- **Fix**: `scripts/fork/foreman_overlay/0007-patch-file-skips-marked-by-message.patch`. `detector.detect` marks a
  `test-skipped` finding in a `.patch` or `.diff` file that such a line names exactly. It still blocks until a person
  runs `/foreman allow <id>`; every other rule and every other kind of file is as before.
- **Evidence**: 8 new tests, 14 of 14 mutants caught, the four Foreman test files around it 261 passed, the full suite
  with the same 38 failures with and without it. The saved diff of the refused commit, in a scratch repository with a
  throwaway grants store: 14 plain blockers before; after, 14 marked findings under 9 ids, blocked until the ninth is
  allowed.
- **Still not true**: the installed plugin does not have it. It goes live only after Adam's go: `apply.sh`, then a
  restart of the process that runs the hook. `apply.sh` applies the whole series, so any run of it before that go
  activates 0007 as well.

### 2026-12-21 — the Mac canary deployer verifies a remote-mode Mac's own gateway, not ports 9120/9119

- **Symptom**: `upstream_sync_deploy.py --mode mac` rejected `v1.0.6-promoted` on 2026-12-17 with
  `health: port 9120 health did not match fe7c5e5382d0: Connection refused`, rolled the checkout
  back and marked the SHA rejected; the MacBook's live checkout stayed on `fe7c5e5382d` while the
  workstation moved on, and any later promoted tag with Hermes.app open would hit the same reject.
- **Cause**: the MacBook's Hermes.app is a remote-mode client of the workstation backend
  (`connection.json` has `mode: remote`), so no local `hermes-desktop-serve` listens on 9119 and
  the local launchd gateway has no `webapp:` section, so it serves `/api/health` on an ephemeral
  loopback port (e.g. 127.0.0.1:49224) rather than 9120. `check_health` still required both fixed
  ports whenever Hermes.app was running.
- **Fix**: `mac_expected_local_ports()` returns `[]` for a remote-mode client without a webapp
  (local mode and an unreadable config keep 9120/9119); `check_health` then probes the running
  launchd gateway on the port its pid actually listens on (lsof), requiring `ok`, `commit ==
  target`, a new pid after an update and the same pid across a settle re-check. A health failure
  whose pre-update probe never answered rolls back and alerts `COULD NOT VERIFY` for up to three
  attempts instead of rejecting the SHA. A green deploy with Hermes.app open records
  `bundle_pending`; the next idle tick after the app quits re-runs `hermes update` to install the
  rebuilt bundle and checks the installed app stamp.
- **Evidence**: `tests/scripts/test_upstream_sync_deploy.py` (remote mode never expects
  9120/9119; ephemeral-port gateway health; unverified rollback; app-open deploy via the gateway
  probe; bundle pending then refreshed after quit); `scripts/pre_push.py --files` and
  `scripts/check --only health` clean.
- **Still not true**: the installed copies on both machines (`~/.local/bin/upstream_sync_deploy.py`)
  must be replaced from this commit; a Mac whose gateway is already dead before an update is
  retried three times rather than diagnosed further.

### 2026-12-21 — the Desktop update hand-off skips a `flock` that cannot lock

- **Symptom**: every in-app Update on the MacBook aborted with "The updater couldn't start, so
  nothing was changed and Hermes keeps running as before"; `desktop-update-handoff.log` showed
  `update marker lock is busy (or no flock/perl to take it): treating the marker as owned` and
  `Another Hermes update is already running (process unknown)` (exit 2) while no update ran.
- **Cause**: `marker_lock_tool()` chose `flock` on `command -v flock` alone. devkitPro installs
  its own `flock` at `/opt/devkitpro/tools/bin/flock`, and `/etc/paths.d/devkitpro-tools` puts
  that directory on the PATH of login shells (and so of the Desktop when launched from one);
  macOS SIGKILLs that binary on launch, so `fd_flock 9 10` failed and `marker_locked` answered
  75 (busy) before every claim.
- **Fix**: `marker_flock_usable()` probes `flock -x -n "$MARKER.lock" true` before selecting it;
  a binary that dies or rejects the util-linux `<file> <command>` interface falls through to
  perl.
- **Evidence**: `tests/scripts/desktop_update/test_desktop_update_posix_marker_lock_tool.py`
  (a `flock` exiting 137 falls back to perl; a working one is still chosen) and the existing
  posix marker/hand-off protocol suites pass; with the devkitPro directory first on PATH the
  probe skips its `flock` and `marker_lock_tool` picks perl.
- **Still not true**: only `marker_lock_tool` is probed; `checkout_lock_held` already prefers
  perl and python3 ahead of flock. A host with neither perl nor a working flock still fails
  closed.

### 2026-12-20 — dependency-changing releases provision their own environment and lockfiles are regenerated, not hand-merged

- **Symptom**: v1.0.8 changes `uv.lock`, `pyproject.toml`, `pm/**`, `pnpm-lock.yaml` and
  `apps/desktop/package.json` (adding react-colorful 5.9.0). The gate runs in a no-network bwrap
  with the checkout's base environment and the base `node_modules`; the regression check would
  have run the merged tree on the base environment; and `pnpm-lock.yaml` was a resolver conflict
  a model was being asked to hand-merge. A gate trial had checked the bare v1.0.8 tag instead of
  a merge commit, so none of this path was exercised.
- **Cause**: nothing provisioned dependencies for a merged checkout, and `scripts/hermes-python`
  in the sandbox would try to sync the checkout env when the merged lockfile changed input
  mtimes. `pnpm` for the JS lane resolved from the user's nvm rather than the pinned tool, and
  the resolver trigger (`Popen` of `hermes cron run`) was a child of the cron wrapper's cgroup,
  so cron-tick triggers logged "triggered" but never ran.
- **Fix**: `provision.py` runs `setup-hermes.sh --runtime-only --test-environment` in the merged
  checkout inside a networked bwrap (empty home; checkout, its `~/.hermes/installs/<key>` and
  `~/.hermes/tools` bound; no home secrets; env rebuilt from an allow-list) and reads
  `__HERMES_TEST_PYTHON` from `pm.environments --format sh`; `pnpm fetch` (networked) then
  `pnpm install --offline --frozen-lockfile --ignore-scripts --frozen-store` (no network) with
  the metadata cache under `~/.hermes/tools/pnpm-cache`. `regress_check.py` runs the base suite
  on the base env and the merged suite on the merged env and records both; the driver passes the
  merged interpreter to `gate.sh` (`UPSTREAM_SYNC_TEST_PYTHON`/`HERMES_PYTHON`, no
  `__HERMES_ACTIVATED`) and provisions pnpm for the gate. `lockfile_check.py` (gate stage 2b and
  before the regression suite) rejects conflict markers and any git/url/path/non-PyPI/
  non-npm-registry source neither base nor tag had; lockfiles are excluded from agent conflicts
  and a packaged resolution that still lists one has that entry ignored — a conflicted lockfile
  is regenerated (`uv lock` / `pnpm install --lockfile-only`, seeded
  from the tag), an unconflicted one checked (`uv lock --check` / `--frozen-lockfile`) and
  regenerated if stale. Candidate install dirs are GC'd to the newest two; provisioning failures
  are verdict `provision_error` (retried 12h, alerted after 24h, `provision-hold` after three
  attempts; never a land). The resolver trigger and the regression check both run as their own
  `systemd-run --user` units.
- **Evidence**: 68 upstream-sync tests pass across lockfile, provision, regress and release
  suites; the real v1.0.8 tree provisioned in the sandbox (`provision_testenv` 9.6 s, pinned
  pnpm 12.15 fetch + offline install) and both lockfile checks passed on it; a conflicted
  `pnpm-lock.yaml` merge test regenerated through the merge path. A true end-to-end gate
  rehearsal on the resolver worktree's real v1.0.8 merge (base `7fd49c76`, tag `v1.0.8`,
  28 conflicts packaged locally) ran every new stage: foreman clean, lockfile source pre-check
  OK, conflicted `pnpm-lock.yaml` regenerated from the merged manifests, merged env provisioned
  and passed to the gate (`typecheck (desktop)` OK with react-colorful 5.9.0), static checks OK,
  candidate-guards run with the merged interpreter. The gate failed only on v1.0.8 content gaps
  outside dependency provisioning: pinned base contract tests import `TRANSCRIPT_BATCH_MAX`
  removed by v1.0.8 (plus three managed-scope default assertions), pre_push health on three
  upstream-growth findings (`session-states.ts` openSessionTile CC 23>22,
  `use-session-tile-delegate.ts` resumeTile CC 24>23, `update_cmd.py` 2059>2051 lines),
  `oxlint (desktop)` two unused imports in the resolver's `list.tsx`, and candidate-guards
  `backend-imports` on `agent/account_usage_google.py`.
- **Still not true**: v1.0.8's resolver blocked on those non-conflicted health findings, so it
  has no resolution or regression report yet and will stay blocked until the fork carries the
  contract-test bridge and health allowances (v1.0.6 precedent); a new dependency that cannot be
  built offline after `pnpm fetch` still surfaces as `provision_error`; a resolver edit touching
  test files remains uncovered; the per-install-key cost is ~750 MB Python + ~1 GB
  `node_modules`, so only two candidates are kept and a fresh base still needs its own check.

### 2026-12-21 — the gate retries pinned contract tests with upstream's own updates; v1.0.8 pre-merge bridge

- **Symptom**: v1.0.8 (patch, soak satisfied) could not land: the resolver refused a clean resolution over three
  health findings in files it may not edit, and the real-merge gate rehearsal failed on four content gaps.
- **Cause**: (1) the judge pins `tests/` to the base, so four authority contract test files that upstream changed
  together with its API (delegation ledger, prune, mutation commands, subagent ledger; the in-memory reference
  backend gained verbs) failed against the new source; (2) v1.0.8 moved `lsp.install_strategy`'s default to
  `manual` and migrates a stored `auto` once, which broke three fork-owned managed-scope tests that used that
  leaf as their example; (3) upstream's accumulated growth (CC 22->23 and 23->24, a 2051->2059-line file) tripped the
  ratchet that caps units at the fork's value; (4) a NEW upstream guard rule (`state-db-sql`) rejects the fork-only
  `agent/account_usage_google.py`; (5) the resolver ran the gate itself and withheld its output.
- **Fix**: `contract_overlay.py` + a gate retry: when the pinned contract run fails, rerun once with upstream's copy of
  every `tests/` file the fork never modified since the merge base (changed, added or deleted by the release);
  tests the fork modified or added stay pinned, and a passing retry is logged and notified as a `gate-notice`. The
  managed-scope tests use `lsp.package_manager` instead (no migration). Three `# health: allow` comments carry the
  upstream growth, as for v1.0.3 and v1.0.6. `scripts/ci/state_db_access_allowlist.tsv` lists the fork's usage-pill reader
  and merges by a `union_lines` resolver so the release's own entries survive. The resolver prompt now forbids
  running the gate or refusing for anything outside the conflict markers.
- **Evidence**: a full gate rehearsal on the real v1.0.8 merge (resolver output re-keyed to the new base) passes the
  pinned contract retry, every pre-push guard including health, oxlint and desktop typecheck, the static F821 check and
  the candidate guards; the Foreman scan is clean. Unit tests cover the overlay planner, the worktree edit and
  the union resolver.
- **Still not true**: the retry is still a per-release trust in upstream's tests for fork-unmodified files. Not
  automated yet: per-metric credit for upstream growth in the ratchet (this release took the three comments), a
  grandfathering of new upstream guard rules for files the merge did not touch, and reuse of a resolution when the
  base moves without touching its files. A fork-modified test that depends on an upstream-changed helper still
  needs a bridge.

### 2026-12-20 — `kanban reclassify-silent-bursts --limit` no longer reads the dispatcher in the parser

- **Symptom**: the full-suite regression check of upstream v1.0.7 against fork main reported 190
  previously-passing tests now failing; 141 of them were one `NameError: name 'kbd' is not defined` at
  import of `hermes_cli/kanban_parser.py`, which took the whole `hermes kanban` CLI and ~25 test files
  with it. The contract gate (1090 tests) was green on the same merge.
- **Cause**: the fork's `reclassify-silent-bursts` parser entry used `kbd.INFRA_REOPEN_PER_TICK` as the
  `--limit` default; upstream v1.0.7/v1.0.8 moved the parser's constants to `kanban_constants` and
  deleted the module's `kanban_db_dispatch as kbd` import. Different hunks, so git merged it cleanly
  and the result only failed at runtime.
- **Fix**: `--limit` defaults to `None`; `kanban_ops._cmd_reclassify_silent_bursts` already falls back to
  `kbd.INFRA_REOPEN_PER_TICK`, so behaviour is unchanged. `tests/hermes_cli/test_kanban_parser_release_compat.py`
  pins the default. A scratch merge of v1.0.8 now leaves no `kbd.` reference in the parser.
- **Evidence**: the parser, silent-burst, infrastructure-recovery, kanban CLI and lazy-import tests pass;
  the 141 tests that failed on the merged v1.0.7 tree passed after the equivalent one-line import.
- **Still not true**: this covers the one reference the check found. A fork-only line that uses a name an
  upstream release stops importing elsewhere is still invisible to git; the regression check is what
  catches it, and the sync does not enforce that check yet.

### 2026-12-17 — YAML reads use the pure parser with a signature-cached config parse, and capped child scopes cannot spill to swap

- **Symptom**: the gateway died at 01:54:16 with `Fatal Python error: Segmentation fault`
  (systemd `code=dumped, status=11/SEGV`) inside an AnyIO worker thread reading a profile's
  `config.yaml` (web proxy -> `load_gateway_config` -> `read_yaml_layers` ->
  `config_backend.FileBackend.read_path`); faulthandler's Python stack showed
  `Garbage-collecting` above `ruamel.yaml.resolver.resolve` and its C stack ran through
  `ruamel.yaml.clib`'s `_ruamel_yaml` C parser. In the same five hours the gateway's capped
  terminal scopes (`hermes-worker-proc-*.scope`) exited with lines like `4G memory peak, 19.8G
  memory swap peak`, the box logged memory PSI full 10-31% while `MemAvailable` was ~40 GB and
  swap used 16.4 GB, and `/proc/vmstat` counted 285 GB swapped out since boot.
- **Cause**: `hermes_yaml.safe_load` tried the C parser first (`pure=False`) and only fell back
  to the pure parser on `YAMLError`, so every config read ran inside `_ruamel_yaml` where a
  crash takes the whole process down (a Python parse raises instead). Separately
  `gateway/systemd_scope.py::_systemd_scope_argv(memory_max=True)` passed only `MemoryMax=`
  (min(1 GiB default, own cgroup limit, physical/2) capped at `_WORKER_MEMORY_MAX_CAP_BYTES` =
  4 GiB) and no `MemorySwapMax`; with swap unlimited the cap became a spill wall — the kernel
  swapped the job's own pages in and out instead of OOM-killing it, while `worker_cgroup.py`
  already sets `MemorySwapMax=0` ("MemoryMax is the kill line, not a spill line").
- **Fix**: `safe_load` and `roundtrip_yaml` use `pure=True` only (dumps were already the Python
  emitter). To pay for the pure parser (~62 ms vs 12.6 ms C for the 44 KB profile config),
  `FileBackend.read_path` caches the parse on `file_cache_version` (stat signature + racy
  content digest, so a same-tick same-size rewrite misses) and returns a `deepcopy` (0.47 ms):
  an unchanged config costs one signature probe + copy. `_systemd_scope_argv` adds
  `--property MemorySwapMax=0` when it sets `MemoryMax=`. The two remaining in-process
  `YAML(...)` sites that defaulted to the C parser — the write-gate YAML lint
  (`tools/builtin/files/lint.py`) and the xAI retirement rewrite (`hermes_cli/xai_retirement.py`)
  — also pass `pure=True`.
- **Evidence**: `tests/test_hermes_yaml.py` asserts `safe_load` constructs `YAML(..., pure=True)`
  and `roundtrip_yaml().pure is True`; `tests/hermes_cli/test_config_backend_read_path_cache.py`
  proves one parse per unchanged file, caller isolation (mutating the result does not poison
  the cache) and a reparse after an atomic replace; `tests/tools/test_systemd_scope_swap.py`
  proves a capped scope carries `MemorySwapMax=0` and a foreground scope carries neither.
  117 config/scope tests plus 18 `test_process_registry` memory/scope tests passed. Live
  without a restart: the prefix drop-in `~/.config/systemd/user/hermes-worker-.scope.d/50-swap.conf`
  applies `MemorySwapMax=0` to the running gateway's next terminal scope (verified on a probe
  scope: `DropInPaths=...50-swap.conf`, `MemorySwapMax=0`). `tests/tools/builtin/files/test_lint.py`
  and `tests/hermes_cli/test_xai_retirement.py` assert the pure parser at both sites.
- **Still not true**: the restart the earlier note could not make happened on its own — the
  `hermes update` started at 02:09:57 (`hermes-update-sessions-1797494965.service`) sent SIGUSR1
  requesting a graceful restart, the gateway waited out its 1800 s bound, and systemd restarted
  it at 02:42:49 (pid 815708 -> 987645, restart counter 6), so the running gateway now serves the
  pure parser, the config parse cache and the scope argv with `MemorySwapMax=0`. No core file survived to name the crash
  mechanism (apport: "executable does not belong to a package") and bad RAM was not ruled out
  (memcanary last reported corruption 2026-12-03). `memcanary.service`'s `MemoryHigh=1900M`
  sat below its 1.95 GB working set (17487 high events, 1.06 GiB swapped/cached); fixed the
  same night through the root helper (drop-in `50-memory-limits.conf`: `MemoryHigh=infinity`,
  `MemoryMax=8G`, `MemorySwapMax=0` — 4G OOM-killed the canary because its build transient
  peaks 4.6G; after the restart memory.events is all zero and it stays resident). The 23:12-23:27 PSI window (avail fell ~17 GB, no swap growth) is not explained
  by the capped scopes and was not traced further.

### 2026-12-17 — conversation lists leave out one-shot, kanban and tool runs unless asked

- **Symptom**: Hermes Mobile's session list filled with untitled rows — the untitled entries were
  `source=oneshot` background runs (script-invoked `hermes chat -q` / `-z`), which the app listed
  interleaved with real chats. Desktop's Recents never shows them, and archive from the phone did
  not clear them.
- **Cause**: `GET /api/sessions` applied no default source deny-list (`exclude_sources` is the
  caller's choice; the desktop sidebar passes `acp,cron,kanban,oneshot,subagent,tool`, the mobile
  list passes cron/subagent only), so one-shot runs — which carry no title — consumed the page
  before pagination. Upstream PR #159367 carries the same fix and is still open; this is a
  fork-local port onto v1.0.6.
- **Fix**: `hide_internal_sources()` in `hermes_cli/session_listing.py`; `get_sessions()` in
  `hermes_cli/web_routers/sessions.py` merges `INTERNAL_LISTING_SOURCES` (oneshot, kanban, tool)
  into `exclude_sources` after the subagent scope unless the caller names `source`/`sources` or
  passes `include_internal=1`. The dashboard Sessions page opts in for its list and overview
  reads (`web/src/lib/api-session-query.ts`, `web/src/pages/SessionsPage.tsx`).
- **Evidence**: `tests/hermes_cli/test_internal_sources_listing.py` (2 passed, includes default
  list, explicit `exclude_sources=cron`, explicit `source`/`sources` opt-in, `include_internal=1`
  and limit/offset totals); `web/src/lib/api.test.ts` + `web/src/pages/SessionsPage.test.tsx`
  (37 passed); related web/session suites 71 passed.
- **Still not true**: the live gateway (:9120, serves the mobile app) and `hermes-desktop-serve`
  (:9119) hold the pre-change modules until they restart; the untitled one-shot rows already in
  `state.db` were archived by hand this turn (they stay in the DB, out of the default list), and
  the upstream PR stays open until merged.

### 2026-12-17 — root-disk alerting and vault offload

- **Added** the out-of-band watchdog script to the canonical repo
  (`scripts/fork/upstream_sync/watchdog.sh`) and a root-filesystem usage check: alerts Discord
  via the existing `alert` gate when `/` exceeds `UPSTREAM_SYNC_DISK_WARN_PCT` (default 75%,
  once per day per key) and a separate critical alert over 90%.
- **Cleanup**: moved cold data from the SSD to `/mnt/vault/ssd-offload/20261217/` (PS5 fpkg
  workspace with a scratch symlink, the cold sunnypilot repo with a symlink, the cold cuts and
  android-sdk trees with symlinks), deleted old quick/pre-update state snapshots; `~/backups/ps5-loader`
  was left untouched per its DO-NOT-DELETE second-copy rule.
- **Dead-man**: GitHub Actions schedule never fired on the new deadman repo (only manual
  dispatches appeared), so the external heartbeat check now runs from pve01 cron
  (`/root/d.py`, source `scripts/fork/upstream_sync/pve_deadman.py`, every 15 min, reading the
  `heartbeat` branch through the GitHub API and posting to Discord); the local watchdog no longer
  alerts on GitHub's last workflow run. Root disk ended at 74% used (322G of 455G, 114G free).

### 2026-12-17 — canary deployer no longer re-runs updates or forces a full backup

- **Incident**: after v1.0.6 landed, a desktop update at 02:24 UTC was interrupted when its own
  dashboard cleanup stopped `hermes-desktop-serve` (the unit it ran inside); the sync deployer
  timer then fired at 02:30, saw live HEAD already at the target, and started a second
  `hermes update --yes --backup ...`. `--backup` forces a FULL zip of `HERMES_HOME`; it spent
  13 min scanning/archiving (and aborted at a giant profile DB after reboot's rerun took another
  10 min) while the update fence made the dashboard relay refuse connections
  (`gateway_draining:update_paused`). The gateway health endpoint answered, but the app could not
  connect until the reboot cleared the update. Disk was also at 96% (18G free).
- **Fix**: the deployer now (a) skips its cycle when an update marker PID is alive or the checkout
  update lock is held, (b) when live HEAD already equals the target, runs the normal checks and
  records success without running `hermes update`, (c) runs `hermes update --yes --no-backup`
  (its own quick snapshot already ran) instead of `--backup`. Removed the unused `-o quick.zip`
  argument to the quick backup.
- **Evidence**: diagnostics in `~/.hermes/cache/upstream_sync/v106_deploy_incident_2026-12-17.md`;
  ruff and health clean.
- **Still not true**: upstream's own dashboard-launched update still kills itself at the
  dashboard cleanup when the dashboard is `hermes-desktop-serve` (only `hermes-dashboard.service`
  is special-cased); run updates from the deployer/CLI until upstream fixes it. The quick
  snapshot is not importable by `hermes import` (expects a zip), so rollback remains git reset +
  gateway restart; disk is 96% full from old `~/.hermes/cache/scratch` (56G).


### 2026-12-17 — v1.0.6 pre-merge bridge: API-adaptive contract test and session_authority line allowance

- **Symptom**: v1.0.6's merged source requires `claimed_at` on `settle_auto_refusal`, but the
  pinned base contract test calls it without it; `gateway/session_authority.py` also grew from
  1958 to 2009 lines (cap 2000), failing the health guard.
- **Cause**: upstream changed an authority API and updated its own contract test, while the gate
  judge deliberately pins `tests/` to the pre-merge base; the file-line ratchet counts upstream
  growth in a fork-tracked file.
- **Fix**: base contract test now passes `claimed_at` only when the running implementation
  accepts it (`inspect.signature`), so it is green on both the old and merged source; added a
  `# health: allow FILE_LINES` allowance on `gateway/session_authority.py` for upstream's v1.0.6
  growth, matching the v1.0.3 precedent. Merge resolution will take upstream's updated test file
  for fork main; the pinned judge keeps the bridge version.
- **Evidence**: `tests/contracts/authority/test_subagent_ledger_contract.py` green on base;
  `scripts/check --only health` 0 blocking/0 advisory.
- **Still not true**: the merge itself still needs to run through the gate; future upstream
  contract-test API changes will need the same bridge or a gate redesign.

### 2026-12-17 — sensitive-path check diffs from the merge base, not the fork tip

- **Symptom**: upstream `v1.0.6` was held as touching fork-controlled paths even though the
  upstream diff never touches `scripts/fork/**`; the hold listed every fork-only file as a
  deletion.
- **Cause**: `sensitive_diff` compared the whole fork tip (`base`) to the upstream tag, so every
  path that exists only in the fork showed up as deleted; every future release would hold the same
  way and re-alert daily.
- **Fix**: resolve `git merge-base <base> <tag>` first and diff that base..tag, so only changes the
  release actually brings in are tested against `SENSITIVE_PREFIXES`. Added
  `test_fork_only_paths_do_not_count_as_sensitive`.
- **Evidence**: 18 unit tests pass; v1.0.6 now classifies as Tier 2 only by its real conflicts
  (`agent/prompt_builder.py`, `apps/desktop/src/app/contrib/wiring.tsx`,
  `hermes_cli/env_loader.py`) with `sensitive=[]` once checked against merge base `e84079c39520`.
- **Still not true**: the state file's existing `held` record is re-evaluated on the next run;
  the manual v1.0.6 landing still needs a resolution for those three files.

### 2026-12-17 — machine-account Unix isolation, promotion canary deployers and external dead-man

- **Unix key isolation**: bot signing/deploy keys now live under `/var/lib/upstream-sync/keys`
  owned by the `upstream-sync` system account (0700 dir), unreadable by `adam.durham`; root-owned
  `/usr/local/sbin/upstream-sync-land` (sudoers NOPASSWD for adam) validates its own repo path,
  SHAs and refs, then creates signed merge commits (`sign-commit`), pushes signed commits
  (`push`, parent must equal remote main) or signs+pushes promoted tags (`sign-tag`). Driver
  `sync_upstream_release.py` switches to helper mode when the private key is absent (unit tests
  still use a temp `--signing-key`), writes `deploy_request.json` on a production land, and
  `maybe_promote` signs a `<tag>-promoted` tag once `PROMOTE_HOURS` (4h) after landing and the
  workstation deployer recorded `last_success` for that SHA. GitHub machine account creation
  remains a human step (email verification); commits still verify under the owner's account.
- **Canary deployers**: `upstream_sync_deploy.py` (workstation systemd user service+timer every
  15m; Mac launchd agent every 30m with 300s HID idle gate). Workstation acts on
  `deploy_request.json`, Mac polls newest `*-promoted` tag; both verify signatures against the
  bot + owner public keys, update via `hermes update --branch main --channel main` after a quick
  backup snapshot, assert HEAD==target and signature, check version, health (`/api/health` commit)
  and agent turn (plus sync cron job on the workstation), roll back and mark the SHA rejected on
  failure, and report to Discord. Mac LaunchAgent installed/loaded via a separate Terminal shell
  (gateway blocks launchctl); Mac script is Python 3.9 compatible.
- **External dead-man**: public repo `adurham/hermes-deadman` with hourly Actions workflow
  `deadman.yml` (push via write deploy key; Discord bot token/channel as repo secrets). The
  systemd watchdog now pushes `heartbeat.json` (state copy + timestamp) to the `heartbeat` branch
  every hour and checks the workflow's latest run via GitHub API; the workflow alerts Discord
  when heartbeat >3h old or `last_success` >14h. Mutual coverage.
- **Evidence**: 17 unit tests pass; helper rehearsal `v1.0.5-rehearsal6` landed
  `e33dff9a2fc9` through helper sign-commit + bwrap gate + helper push, GitHub verified true;
  helper sign-tag rehearsal created/verified a signed promoted tag (deleted after); workstation
  dry-run and Mac dry-run accepted a signed commit/tag and printed would-deploy; LaunchAgent
  loaded (`run interval 1800`) and ran (skipped busy); deadman workflow run 49954463849 green;
  watchdog heartbeat push logged and API check clean; Discord post/delete test 200/204.
- **Incident cleaned**: during the broken-helper window an unsigned rehearsal merge commit
  (`1b3070c9f14`, `v1.0.5-rehearsal5`) was accidentally pushed on top of main because the local
  staging branch still held it when the helper fix was committed. Removed the leaked file in
  bot-signed `210e5933f0b` (GitHub verified true); the unsigned commit remains in history
  (non-fast-forward ruleset blocks rewriting). Lesson: reset staging before committing a fix.
- **Still not true**: no GitHub machine account (human); real promotion + live machine deployment
  not yet exercised end to end (first real landing after v1.0.6 will test); deployer rollback is
  best-effort (git reset + `hermes import` + gateway restart) and not yet exercised live; gh token
  still carries `admin:ssh_signing_key`; v1.0.6 is held on sensitive paths; a42a3b2 write-up and
  paused upstream-plugins-merge remain.

### 2026-12-16 — the `claude-code` web child drops an inherited `ANTHROPIC_BASE_URL`, and the boundary baseline takes v1.0.5's sites

- **Symptom**: two unrelated things. (1) The web provider's child inherited `ANTHROPIC_BASE_URL`, so a proxy or gateway set
  for Hermes would have received the search query and the fetched URLs as a side effect; the `claude-code` provider entry
  listed it under "still not true". (2) `tests/scripts/test_boundary_lint.py::test_boundary_violations_do_not_rise_above_the_baseline`
  failed on fork `main` after the v1.0.5 sync, and `python scripts/boundary_lint.py --check` named seven new sites.
- **Cause**: (1) `_STRIPPED_ENV` held only the three credential variables, which are the ones that make Claude Code bill an
  API key. It was never meant to leave the endpoint override in. (2) v1.0.5 added reflection and `inspect.signature` sites in
  files this fork does not own, and the sync landed them without regenerating the baseline.
- **Fix**: (1) `ANTHROPIC_BASE_URL` joins `_STRIPPED_ENV` in `plugins/web/claude_code/provider.py`. `web.claude_code.env` is
  applied after the strip (`_child_env`), so a base URL named there still reaches the child; only an inherited one does not.
  `apps/docs/content/en/user-guide/features/web-search.md` says so. `CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CONFIG_DIR` and the
  Bedrock/Vertex switches are left alone (`CLAUDE_CONFIG_DIR` is how Hermes points at its own Claude login). (2) `python
  scripts/boundary_lint.py --update`. The diff is exactly seven sites, all upstream's, accepted into the baseline and not
  rewritten: `getattr` in `agent/turn_empty_response.py` 9 to 10, `agent/turn_finalizer.py` 44 to 45,
  `agent/turn_iteration_prep.py` 9 to 10 and the new `agent/turn_final_response_contract.py` (3); `inspect.signature` in the
  new `gateway/run_turn_persistence.py`, `gateway/session_managed_worker.py` and `hermes_cli/subcommands/pause.py` (one each).
- **Guard**: two provider tests. An inherited `ANTHROPIC_BASE_URL` must not appear in the fake `claude`'s recorded
  environment, with `CLAUDE_CONFIG_DIR` set beside it as a positive control that the recording does see what passes; and a
  base URL set under `web.claude_code.env` must still arrive, over an inherited one. The provider suite is now 25 tests.
- **Evidence**: `tests/plugins/web/test_claude_code_web_provider.py` and `test_claude_code_web_dispatch.py`: 29 passed.
  Mutant: dropping `ANTHROPIC_BASE_URL` from the strip fails exactly the inherited-URL test (1 failed, 24 passed).
  `tests/scripts/test_boundary_lint.py`: red on the old baseline (1 failed, 9 passed), 10 passed on the new one.
  `run_contract_gate('.')`: 18 paths green. `tests/hermes_cli/test_managed_scope_capabilities.py`: 4 passed.
  `scripts/check` on this tree: 25 ok, with ruff 0.15.22 and ty 1.1.0 (the pinned versions). Tests ran under the existing
  checkout test environment, not a freshly provisioned one.
- **Still not true**: `ANTHROPIC_BASE_URL` is set nowhere on the workstation, so nothing behaves differently today and
  the change has not been seen to matter live. polaris's probe P1-16 does not yet assert that the child's base URL is
  dropped. The baseline update accepts seven upstream sites on faith: nobody checked each one for a contract that could
  be declared instead of probed. `ty check agent/prompt_builder.py` still reports four diagnostics; they are upstream's,
  and the `ty` gate does not count them as new, so they were left alone.

### 2026-12-16 — pinned gate judge (hybrid base/merged tree) and bwrap sandbox around the gate

- **Why**: the gate ran contract gate and `scripts/pre_push.py` from the merged tree, so a release
  (or anything upstream touched among the checks/tests/configs) could weaken its own judge; and
  the gate ran with the user's home visible.
- **Pinned judge** (`gate.sh`): Foreman still scans the real merged HEAD with the deployed pinned
  `foreman_scan.py` + `foreman_plugin`. Then the gate builds a hybrid judge commit in a temporary
  worktree from `$PRE` (base): judge paths (`scripts/`, `tests/`,
  `hermes_cli/update_contract_gate.py`, `ruff.toml`, `pyproject.toml`, `uv.lock`,
  `setup-hermes.sh`, `activate*`, `lefthook.yml`, `.github`) stay at base while every other
  changed path is overlaid from the merged tree; commits it detached, checks it out in the
  staging checkout (same repo path so the dev env stamps stay valid), runs contract gate +
  `pre_push.py --repo . --base $base --head HEAD` there, and restores the branch via trap.
- **Sandbox** (`sync_upstream_release.py`): `--sandbox auto|on|off` (default auto = bwrap for the
  default pinned gate only; custom `--gate-cmd` tests/rehearsals stay unsandboxed). `bwrap
  --unshare-net --unshare-pid --tmpfs HOME` exposes only the staging repo (rw), a fresh gate work
  dir (rw, HOME/HERMES_HOME/XDG/TMPDIR), the pinned deploy dir (ro), `~/.hermes/tools` (ro) and
  the checkout's `~/.hermes/installs/<key>` (ro); no `~/.ssh`, no `~/.hermes` config/plugins, no
  tokens, no network. `gate_env` supplies the checkout's existing dev env sentinel/test Python
  so activation does not try to install inside the sandbox.
- **Evidence**: landed on fork main (4c3f8242fe7, f4b0656e243, 6db086591ca, 822e39bbeaf); unit
  tests 16 passed; live rehearsal of synthetic `v1.0.5-rehearsal4` (docs note + `.github` workflow
  touch) through the pinned driver ran Foreman on the merged HEAD, built the hybrid judge commit
  and ran contract gate + pre_push inside bwrap with no network and no `~/.ssh`/home secrets
  (35s gate), landed `a89a05a50502` to a throwaway ref, GitHub `verified: true`, `.github`
  preserved, then cleaned up; sandbox probe confirmed `~/.ssh` absent and DNS/network blocked.
  Current tree gate green; armed wrapper silent.
- **Still not true**: dependency-changing releases may fail the sandboxed gate closed (no network
  to provision a new env), going to handoff; machine-account signing key and canary deploy remain.

### 2026-12-16 — automatic Tier-2 conflict resolution worker during the soak window

- **Why**: automatic landing was on, but non-deterministic conflicts fell back to a Tier-2 handoff.
- **Driver**: while a release soaks, the driver previews conflicts with `git merge-tree`; if the
  preview is Tier 2 (non-sensitive, non-deterministic) it writes `pending_resolution.json` and
  triggers the Hermes cron agent job `upstream-sync-resolve` (id stored beside the deployed driver
  in `RESOLVER_JOB_ID`; retried at most every 6h during soak, failures at most daily). The agent
  works only in `~/repos/hermes-agent-upstream-sync-resolver` via
  `~/.hermes/scripts/upstream_sync_resolver_prepare.sh`, resolves only the conflicted paths
  (FORK.md entries as the intent record), never pushes, and packages the result with
  `upstream_sync_resolver_package.py` into `<state>/resolutions/<tag>__<sha12>__<base12>/`.
  The driver accepts a resolution only when tag/sha/base match, every path is in the conflicted
  set (nothing broader), hashes match, UTF-8 text, no conflict markers; otherwise it stays Tier 2.
  On push-race base changes the resolution is revalidated or rejected as `resolution-stale`.
  Sensitive fork-tooling changes still hold and never reach the worker. The full gate still runs
  before landing; the agent never pushes.
- **Evidence**: unit tests 16 passed (valid resolution lands a conflict; extra-path and
  marker-tainted resolutions rejected); live worker run on synthetic tag v1.0.5-rehearsal3
  (pm/environments.py conflict) resolved to `except (OSError, ValueError, KeyError, AssertionError)`
  keeping the fork guard comment; driver landed it to a throwaway ref after gate; see detail file.
- **Still not true**: worker relies on the main model and may report blocked; broader fork changes
  still require a normal fork commit to main first; contract gate/pre_push pinning and gate
  sandbox remain later.

### 2026-12-16 — upstream sync goes automatic: soak from first sighting, .github preserved, armed latch, pinned judge, out-of-band watchdog

- **Why**: the owner rejected report-only/per-release "go" — automatic landing is the point; Fable's
  follow-up said automatic patch landings are shippable once the following guardrails exist.
- **Driver** (`scripts/fork/upstream_sync/sync_upstream_release.py`): soak counted from first
  sighting of the (tag, SHA) pair — 72h patch, 7d minor, 14d major; draft/prerelease refused;
  semver-newer only; at most one minor line per land; one land per 24h; newer-hotfix wait capped at
  10 days. `.github/**` is never taken from upstream: the merge restores the pre-merge `.github`
  tree, asserts no diff, reports the deferred delta; only fork-controlled tooling
  (`scripts/fork/**`, `scripts/check`, `scripts/pre_push.py`, `update_contract_gate.py`) and
  non-deterministic conflicts go to handoff. Tag moved during soak restarts the clock and alerts;
  after landing it disarms. ARMED latch: land mode only runs when `ARMED` equals
  sha256(`MANIFEST.sha256`), otherwise falls back to report-only and alerts. Breakers disarm on
  manifest drift, rewritten origin history, unsigned first-parent commit, post-push verification
  failure (ls-remote + GitHub `verified`), canary failure, tag moved after landing. Push checks:
  merge descends from just-fetched origin and contains the tag SHA; new first-parent commits verify
  against the bot key; gate failures cached per (tag SHA, main tip, manifest) with max two attempts.
  Gate runs in a scrubbed env (throwaway HOME/HERMES_HOME/XDG, GIT_CONFIG_GLOBAL=/dev/null,
  GIT_CONFIG_NOSYSTEM=1, no tokens/ssh-agent) with a process-group timeout.
- **Judge**: `gate.sh` runs pinned `foreman_scan.py` beside itself (deployed copies pin the Foreman
  plugin too); `foreman_scan.py` scans a known-bad canary every run and fails closed on import
  errors, canary miss, scanner errors or report errors.
- **Out-of-band**: systemd user timer `upstream-sync-watchdog.timer` (hourly, Persistent) runs
  `~/.local/bin/upstream-sync-watchdog.sh` (bash/git/jq/curl, its own Discord cred file) checking
  manifest, ARMED, state freshness/error/handoff age, origin ancestry/unsigned tip, weekly alive.
  Cron wrapper now runs `--mode land` under `flock -n` + `timeout -k 60 9000`.
- **Evidence**: tests 13 passed (including `.github` preservation, unarmed fallback, signed
  rehearsal land, gate-failure reset, push-race retry); gate scrub smoke green; synthetic-tier-0
  and negative suite run next; `arm.sh` re-arms after review.
- **Still not true**: automatic resolution of non-deterministic conflicts is not built — those
  still produce a handoff; the gate sandbox (bwrap/uid) and machine-account signing key are later.

### 2026-12-16 — upstream sync hardened after the Fable review (report-only, pinned driver, real gate, dedicated keys)

- **Symptom**: Fable's review of the auto-land pipeline called it unsafe to trust unattended: the
  land path had only run against fake repos, and a real clean merge would likely fail at the
  staging pre-commit hook (needs `source ./activate`), the gate (no venv, contract gate only) or
  the push (gh OAuth token lacks `workflow` scope for `.github/workflows` changes). Errors exited 0
  and alerted once, so a broken pipeline would look identical to a no-op; the driver ran from the
  staging clone it resets; a reverted merge would be recorded "merged" forever; the Tier 1 block
  still emitted a "resolver not implemented" alert before landing.
- **Fix** (`scripts/fork/upstream_sync/`): cron wrapper now runs `--mode report` from a pinned copy
  deployed by `deploy.sh` to `~/.hermes/scripts/upstream_sync/`; `git()` always passes
  `-c core.hooksPath=/dev/null`; staging is cleaned unconditionally; only non-draft releases ≥24h old
  and semver-newer than the last merged release are considered; a moved tag is refused; incoming
  diffs touching sensitive paths (`scripts/fork/**`, the gate, `.github/workflows/**`, home-io
  guard) force handoff; `land()` retries a rejected push up to 3 times; the gate is now `gate.sh`
  (contract gate + `scripts/pre_push.py` over the merged range + `foreman_scan.py` restricted to
  fork-authored content); bot identity `Hermes Upstream Sync <amdnative@gmail.com>` signs with
  `~/.ssh/hermes_upstream_sync_signing` (registered on GitHub); pushes go over SSH with the
  write deploy key `~/.ssh/hermes_upstream_sync_deploy` (`core.sshCommand`, origin now
  `git@github.com:adurham/hermes-agent.git`); unresolved states/errors re-alert every 24h, success
  clears errors, and a 26h `last_success` watchdog runs; driver logs its SHA-256 and alerts on
  drift from origin/main; `upstream-plugins-merge` cron paused (conflict every 6h since 2026-12-15).
- **Evidence**: `tests/scripts/test_upstream_sync_release.py` 11 passed (clean report, 24h re-alert,
  sensitive-path handoff, rehearsal land to `--target-ref` with a failing pre-commit hook, signed
  bot commit, gate failure reset, push-race retry landing on attempt 2, watchdog, missing key).
- **Still not true**: land mode stays disabled (report-only) until the scheduler-driven rehearsal
  (env capture, synthetic tier-0 land to a throwaway branch, fault injection, v1.0.5 replay) passes;
  `upstream-plugins-merge` conflicts still need a hand resolution; the revert-trap rollback is a
  documented manual step in the sync README, not automated.

### 2026-12-16 — the sealed-payload manifest probe tolerates the real-home guard

- **Symptom**: the MacBook's update to `70bdd1fc9db` rolled back at the fork contract gate:
  `tests/plugins/web/test_claude_code_web_provider.py` had 13 of 23 tests fail in ~1.75s with
  `TEST BUG: file I/O against the REAL hermes home: /Users/adam.durham/.hermes/manifest.json`.
  The same commit passes on a checkout outside `~/.hermes`, so the update banner stayed up.
- **Cause**: the live-system guard checks every spawned command with
  `gateway_spawn_intent_subcommand` → `cli_launcher_names()` → `own_cli_command_name` →
  `pm.environments._payload_manifest`, which probes `root.parent/manifest.json`. On the Mac the
  checkout is `~/.hermes/hermes-agent`, so that probe reads the real hermes home and
  `tests/home_io_guard.py` refuses it. `_payload_manifest` already promises that an unreadable
  manifest reads as "not a payload, never an error" but only caught `OSError`/`ValueError`.
- **Fix**: `_payload_manifest` also treats the guard's `AssertionError` as an unreadable manifest.
- **Evidence**: `tests/hermes_cli/test_payload_manifest_guard.py`; on the Mac, the same
  `~/.hermes`-hosted checkout that failed 13 tests passes 23/23 after the change.
- **Still not true**: the guard still logs nothing — a test in a `~/.hermes` checkout silently
  falls back to the default `hermes` launcher name instead of resolving a channel manifest.

### 2026-12-16 — a `done` close that admits open work is refused and handed back

- **Symptom**: desktop chat (`deepseek-v4.1-flash:1214`, session `local-c287f0fc22fd7160fe33be21c79557e1bc03d5cd42b520e4f5a4d8628cadca72`, 2026-12-16
  13:09:21) called `end_turn(status="done", open_items=[])` with a summary saying "Homebrew ELF rung: DONE. fPKG rung: installed, but
  launch fails with CE-100096-6 ... Next: build the test fPKG with a different builder". The harness accepted it
  (`{"accepted": true, "status": "done"}`) although the acceptance criterion (install AND launch) was unmet, and the turn ended.
  The model stopped at every rung checkpoint; only after the owner pushed ("I DO NOT UNDERSTAND WHY YOU REFUSE TO CONTINUE ON YOUR
  OWN") did it continue. Once, `end_turn(status="deferred", open_items=[{owner:agent}])` handed the turn back via
  `close_verdict` WORK_OPEN and it finished the rung immediately.
- **Cause**: `agent/end_turn.py::close_verdict` only refuses what the model admits: agent-owned open items, `deferred`, a user item
  without `needs`, or a terminal status without a blocker. `done` with empty `open_items` is always STOP, and the harness held no
  criterion to check it against: `state_meta` has no `goal:*` row for this session (the `/goal` loop in
  `tui_gateway/prompt_turn.py` — which does run on desktop turns — only runs when a GoalState exists), and `desktop.auto_continue`
  only resumes turns killed by a process/machine crash. Compaction handoff text ("do not resume ... from '## Historical Task
  Snapshot'") and the "report what's left" identity made checkpoints read as the deliverable, but the structural gap is the
  self-certified `done`.
- **Fix**: new stop gate `agent/done_claim_stop.py`, called from the turn-contract CLOSE branch in
  `agent/turn_final_response_contract.py`. For a `done` STOP close after real tool activity it asks the `auxiliary.goal_judge`
  model one narrow question: does the close summary itself say a requested outcome is unfinished/failing and that the agent is
  taking (or leaving) it for itself to do next? The verdict only counts when its `evidence` quote is a whitespace-normalized
  substring of the summary; a refusal reuses the CONTINUE hand-back path (`final_msg` + `[harness check, not from the user]` nudge
  quoting the evidence, `_turn_contract_nudge` row) and offers a neutral exit (keep working / need_input / blocked / deferred /
  re-close done with why the check misread). Fail-open on any judge error/timeout/parse miss; capped at 1 refusal per turn
  (`agent.done_claim_max_refusals`); skipped for active goals, subagents, cron/kanban workers, interrupted turns, low iteration
  budget (`remaining < 3`), or a missing turn-start request. `agent/turn_context.py` captures `_current_turn_user_request` from the
  clean turn-opening message (never a nudge/summary) and resets `_done_claim_refusals`; `hermes_cli/config_defaults.py` adds
  `agent.done_claim_gate: true` (turn-contract path only) and `agent.done_claim_max_refusals: 1`.
- **Evidence**: `scripts/run_tests.sh tests/agent/test_done_claim_stop.py tests/agent/test_turn_contract.py tests/agent/test_turn_context.py`
  green (14 new gate tests incl. the 13:09:21 fixture, 72 existing contract tests, 84 turn-context tests). Replayed the real
  `goal_judge` over the 23 `done` closes of that session: refused all 6 closes whose summary admits unfinished requested work
  (12-15 15:47, 12-15 16:19, 12-16 10:19, 12:43, 13:09, 13:35) and none of the 17 legitimate closes on the final replay; one
  earlier replay missed the 12:43 close.
- **Still not true**: the judge is an auxiliary model and varies between runs (one of four replays accepted the 12:43 close); the
  refusal is bounded to once per turn, so an immediate re-close is delivered (the nudge permits re-closing done with a reason);
  it does not replace `/goal` for a hard persistent completion contract; the running gateway/desktop process keeps the old code
  until the next `hermes update`.

### 2026-12-16 — the managed-scope policy-reader test is checkout-location independent

- **Symptom**: `hermes update` on the MacBook pulled v1.0.5, ran the fork contract gate and rolled
  back: `tests/hermes_cli/test_managed_scope_policy_readers.py::test_passive_update_check_honors_a_managed_opt_out`
  failed with `TEST BUG: file I/O against the REAL hermes home: /Users/adam.durham/.hermes/manifest.json`
  — while the same file passes on the workstation and in a detached worktree outside the home.
- **Cause**: the Mac's live checkout sits at `~/.hermes/hermes-agent`, so the real hermes home is the
  checkout's own home. Two readers resolve their manifest there: `hermes_cli.steward.read_install_stamp`
  (called by the check under test) and `pm.environments.own_cli_command_name` (called by the
  live-system test guard when the test runs `git init`), and `tests/home_io_guard.py` refuses both.
  A checkout outside `~/.hermes` never trips either.
- **Fix**: the test monkeypatches `hermes_cli.steward.read_install_stamp` to `{}` and
  `pm.environments.own_cli_command_name` to `"hermes"` for its duration, so it touches only its tmp tree.
- **Evidence**: `scripts/run_tests.sh tests/hermes_cli/test_managed_scope_policy_readers.py` 6
  passed.
- **Still not true**: the stubbed read means the stamp-version branch of `check_for_updates` is not
  exercised by this test (it was not the managed opt-out path under test anyway).

### 2026-12-16 — synced fork onto upstream v1.0.5

- **Symptom**: the fork was on v1.0.4 (`3158e0779ad`); upstream `v1.0.5` (`e84079c3952`, 1,498 commits,
  1,694 files) was out and the sync job was paused. `git merge-tree` predicted 7 conflicted files.
- **Cause**: overlap on the fork's own surface. Upstream changed the account-usage fetcher signature
  (`_UsageFetcher` now takes a `_UsageAttempt`), added a settings row beside the fork's `newTabTarget`,
  restructured the statusbar model-catalog cache read the fork gates by provider, and — the hard part —
  added `use-reader-hold.ts` (`ReaderHold`, `hold.active`) to the same thread-scroll files where the
  fork carries `followArmedRef` (commit `6c93c217ace`). Both models track reader intent, but upstream's
  `hold` is position/clearance-driven and the fork's armed flag survives an unpinnable frame.
- **Fix** (merge commit `merge upstream release v1.0.5`, seven conflict files):
  - `agent/account_usage.py`: the fork's `_fetch_google_ai_ultra_account_usage` takes the v1.0.5 third
    parameter and still calls the fork-only `agent.account_usage_google` (it does not bind an attempt:
    `destination_bound()` does not cover `google-ai-ultra`; the explicit credential is all it reads).
  - `settings-manifest.ts`: kept both rows, fork `newTabTarget` then upstream `edgeHoverReveal`.
  - `use-statusbar-items.tsx`: took upstream's `focusedCatalogKey` / `tileOwnerRoute` cache read; the
    fork's `allowNousAccountFallback` (Nous or unset provider only) stays and gates the gauge.
    `use-statusbar-items.test.tsx`: kept the fork's non-Nous-provider test alongside upstream's.
  - `list-session-scroll.test.tsx`: kept the fork's "re-pins a live turn that one unpinnable frame left
    above the tail" test and upstream's new `it.each([5, 900])` reader-hold test.
  - `use-thread-resize-pin.ts` / `list.tsx`: keep upstream's `hold` and the fork's `followArmedRef`
    together — `pinnedByPosition` (upstream) and the new `pinnedByFollow` (fork) both require
    `!hold.active` so upstream's composer/reading hold is never overridden; the fork's armed flag still
    re-pins after an unpinnable frame. `layoutRounding` accepts a 2px drop (upstream 1px): the fork's
    restore writes the exact bottom while the library targets 1px above it. `releaseParkedRestore`
    calls `hold.set(false)` before the bottom snap (an offset restore had set hold, and upstream's
    `scrollToBottomUnlessSelecting` refuses while holding — the "unreachable restore" tests were landing
    at 0). Extracted `followResizeShouldPinBottom` so `onResize` stays inside the CC 20 cap (was 25).
- **Evidence**: `tests/agent/test_account_usage.py` + `test_account_usage_google.py` 39 passed;
  desktop `assistant-ui/thread` 93 files / 562 tests passed (incl. `list-session-scroll.test.tsx` 45),
  statusbar + scroll tests 77 passed, settings-manifest tests 6 files / 83 passed; renderer and electron
  `tsc --noEmit` clean; `scripts/check --only health` 0 blocking vs `d2a91e4877b`; contract gate
  `run_contract_gate('.')` → `(True, '16 path(s) green', '')`.
- **Still not true**: the `layoutRounding` 2px window is fork-local and wider than upstream's 1px; the
  fork's Google usage fetcher does not participate in upstream's pool-attempt binding (no
  `destination_bound` route for `google-ai-ultra`); live gateway/desktop-serve and the MacBook app keep
  running pre-merge code until `hermes update` (and the MacBook rebuild) complete.

### 2026-12-16 — upstream releases sync through a staging clone, not the live checkout

- **Symptom**: the six-hourly `upstream-release-merge` job (`8a14aaa66679`) merged into the live
  checkout `~/repos/hermes-agent`; it never landed a release (49 conflict aborts and zero merges in
  `~/.hermes/cache/upstream_release_merge.log` — v0.23.5, v0.23.6 and v1.0.0 conflict-looped) and
  was paused for the v1.0 transition on 2026-12-08. After v1.0.4 landed on 2026-12-13 nobody
  resumed it, so v1.0.5 (published 2026-12-16) sat unmerged with nothing reporting it.
- **Cause**: the old script's only outcome for a conflict is "abort and alert every tick", it
  stages in the checkout the gateway and desktop-serve run from, and it keeps no state to tell a
  new tag from a repeated failure. Conflicts now sit in the fork's own surface — v1.0.5 conflicts in
  7 files (`agent/account_usage.py`, `settings-manifest.ts`, the statusbar hooks, the thread list
  and its scroll test, `use-thread-resize-pin.ts`), where upstream's new `use-reader-hold.ts`
  overlaps the fork's `followArmedRef` — so they need a hand decision, not another abort.
- **Fix**: `scripts/fork/upstream_sync/sync_upstream_release.py` and its README. It stages in its
  own clone (`~/repos/hermes-agent-upstream-sync`, bootstrapped with `git clone --local` from the
  live checkout), resets `main` to `origin/main`, classifies with
  `git merge-tree --write-tree --name-only`, and keeps `~/.hermes/cache/upstream_sync/state.json`:
  Tier 0 (clean merge) is announced once and `--mode land` signs, gates, pushes and verifies the
  remote; Tier 2 (conflict) leaves the staging tree clean, writes `<state-dir>/handoff/<tag>.md`
  and announces once; a repeat of the same state is silent. The cron wrapper
  `~/.hermes/scripts/upstream_release_sync.sh` runs it in report mode and the old job stays paused.
- **Evidence**: `tests/scripts/test_upstream_sync_release.py` 4 passed — clean merge reported once
  then silent, conflict writes the handoff, leaves staging clean and repeats silently, an already
  merged tag is silent, `--mode land` without a gate is refused once. The live run against v1.0.5
  classified Tier 2 and named the 7 conflict files.
- **Still not true**: the first auto-land run has not happened yet; Tier 1 only covers `FORK.md`
  (per-entry files not done, so other lanes still hit the top-anchor conflict); land mode defaults
  its gate to `run_contract_gate('.')` in the staging clone and pushes with the workflow-scoped
  `GITHUB_TOKEN` helper, not a deploy key; the old `upstream-release-merge` job was removed.

### 2026-12-16 — the `claude-code` web provider is back as a bundled plugin, and the gate keeps it

- **Symptom**: under polaris's managed policy (`web.search_backend` / `extract_backend` set to `claude-code`, every other
  vendor untrusted) `web_search` and `web_extract` failed closed on a v1.0.x tree: no provider was registered under that name, so
  `agent/web_search_registry._resolve()` had nothing to hand back. `polaris doctor` did not notice.
- **Cause**: the v1.0 cutover audit classed it PLUGIN (`NOTES-S7.md:10`, `:69-202`, `:275-278`) and it was never installed.
  Nothing in the gate or the launcher required it, so the loss merged cleanly, as the managed-scope loss did.
- **Fix**: `plugins/web/claude_code/` is restored from `0d7bdade7f5`. The v1.0.x provider interface (`plugins/web/_common.py`,
  `agent/web_search_provider.py`) is byte-identical to the one it was written against, so only the process handling changed.
  The lock file is opened with `encoding="utf-8"`. The child is started with `spawn_owned` (new session and process group,
  registered with the owner-death supervisor) and, on every exit path, stopped with `kill_process_tree` and
  `stop_owned_group_survivors`, which also releases the registration. The repo's footgun and detached-spawn checks now reject
  a bare `start_new_session`, `os.killpg` and `signal.SIGKILL`; a SIGKILLed hermes no longer leaves a `claude` child behind
  either. Releasing on every path matters: the first version released only on a timeout, and a group left registered after
  its leader is gone can have its number recycled by a stranger that the supervisor would signal when hermes dies. Three
  `hermes_cli` imports go into `scripts/boundary_lint_baseline.json` beside the provider's `plugins.web._common` ones.
  `MANAGED_SCOPE_CAPABILITIES` gains `web-provider-claude-code` (eleven names), and `CONTRACT_TEST_PATHS`, `lefthook.yml` and the
  workflow run eighteen paths. The `claude` argv and the child's environment handling are unchanged, and the old
  `web.search_chain` setting is not ported.
- **Guard**: the provider's own suite (23 tests, real subprocess against a fake `claude`) and
  `tests/plugins/web/test_claude_code_web_dispatch.py` (4 tests) are in the gate. The dispatch tests show a failed claude-code
  search, and a failed claude-code extract, is not re-sent to another vendor when `web.keyless_rescue` is false, which polaris
  pins, each with a positive control showing the rescue does re-send when it is on. The provider tests assert that a timeout
  kills the child and everything it started, and that the supervisor no longer holds the group after a normal exit, a failed
  exit or a timeout. `test_declared_entry_points_exist` checks `plugins/web/claude_code/plugin.yaml` for the new capability.
- **Evidence**: `tests/plugins/web/` plus the capability and gate-drift suites, 74 passed before the review fixes. After them, a
  52-file web, capability, gate and `plugins.web` set: 1265 passed, with commit signing turned off for that test process only
  (the signer was down, and `tests/agent/test_context_references.py` runs `git commit` in a throwaway repo).
  `run_contract_gate('.')`: 18 paths green. `scripts/check`: 25 ok. The boundary lint `--check` is clean. Mutants: skipping
  the stop on exit fails four provider tests; dropping every group cleanup fails the grandchild test; deleting `plugin.yaml`
  fails the capability and discovery tests. polaris's container probe suite against this tree (at the commit before the review
  fixes) ended with 56 GREEN and 7 INFO, exit 0.
- **Still not true**: each tool has run live once, and only once. On 2026-12-16 `polaris doctor --web-shim` ran one real
  `claude -p` WebSearch on `claude` 2.1.345 through this provider and its parser and passed (5 links, first `www.python.org`,
  8.7 s, exit 0), and a second run recorded the stream as polaris's web fixture, which replaces the 2.1.311 one. The same day
  one `provider.extract(["https://www.python.org/"])` ran WebFetch live (one page, a 3.8k-character summary, 10.5 s) and a
  second recorded its stream as polaris's WebFetch fixture, which P1-16 replays through the real dispatcher. The per-URL
  mapping and the error shapes are still synthetic, and `doctor --web-shim` checks search only (one live call, not two).
  `--max-turns` is absent from `claude --help` on 2.1.345, but the call was accepted and exited 0. polaris's `main`
  requires `web-provider-claude-code` (pushed 2026-12-16); an older polaris does not check for the provider. With
  `web.keyless_rescue` left on (the default, outside polaris), a failed
  claude-code call is re-sent to the keyless free-tier ring (Exa, Parallel, Firecrawl, Keenable). The child's environment
  drops `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and `ANTHROPIC_FOUNDRY_API_KEY`, and, since the `ANTHROPIC_BASE_URL`
  entry at the top of this log, `ANTHROPIC_BASE_URL` too (at this commit it passed through): `CLAUDE_CODE_OAUTH_TOKEN`,
  `CLAUDE_CONFIG_DIR` and the Bedrock/Vertex switches set for Hermes still reach it, so the "Anthropic
  only" premise assumes none of them points elsewhere (`CLAUDE_CONFIG_DIR` is how Hermes points at its own Claude login, so stripping it would change which login the child uses). The
  cross-process lock is under the Hermes home, so two profiles can each run one child against the same login at once. A web
  extract's outer 120 s timeout can fire before the child's own 120 s deadline plus the lock wait, leaving the child
  running in an abandoned thread until it finishes.

### 2026-12-16 — managed-scope follow-ups: strict mode is launch-only, the ACP warm-up honours plugin policy, the gate covers every capability

- **Symptom**: three gaps left by the 2026-12-15 port. (1) `HERMES_MANAGED_STRICT=0` in `~/.hermes/.env` switched strict mode
  off for a process the launcher had started with it on, so a broken managed scope failed open again, and the kanban worker's
  env allowlist dropped the key, so a worker's cold-started gateway ran without it. (2) `hermes acp` imported a memory provider
  that `plugins.disabled` (a name, a glob, or the administrator's managed list) refuses, at startup, before any agent
  existed to refuse it (`plugins/memory/__init__.py::import_memory_provider_module`). (3) Only four of the managed-scope
  suites ran in the contract gate, so a merge could still drop layered dirs, the policy readers, blocked features, the
  `plugins.disabled` globs, the user-dir allowlist or the toolsets opt-in with the gate green.
- **Fix**: `HERMES_MANAGED_STRICT` joins `hermes_constants.LAUNCH_ONLY_ENV_KEYS` (every user-writable layer skips it, the
  `.env` writers refuse it), `kanban_worker_env._HOST_NAMES`, and the desktop app's `PROCESS_ENV_NAMES`
  (`apps/desktop/electron/backend-env.ts`, which deleted the launch value from a named profile's backend whenever the root
  `.env` named the key). The warm-up import asks the same `_provider_dir_refusal` as `load_memory_provider`.
  `CONTRACT_TEST_PATHS`, the `lefthook.yml` line and the workflow now run sixteen paths. `MANAGED_SCOPE_CAPABILITIES` gains
  `strict-mode-launch-only` (ten names), so a launcher can refuse a tree where a `.env` still switches strict mode off; no name
  was added for the warm-up, which is a plugin-policy gap in an ACP path, not something the launcher's policy depends on.
- **Guard**: `tests/hermes_cli/test_managed_strict_launch_only.py` and `tests/acp_adapter/test_memory_warmup_policy.py` are new; the
  first is in the contract gate. The warm-up test has a positive control, because without one its refusal cases pass for the
  wrong reason (a provider directory that lacks the `MemoryProvider` marker is never found, so nothing imports it either way).
- **Still not true**: `polaris` (a separate repo) still only checks the tree on disk, not the one `hermes update` is about to
  fast-forward to; its pre-update target check is tracked in `polaris-bootstrap`. A few pm/diagnostic `plugins.disabled`
  checks match exact names only, not globs. `toolsets_opt_in` does not cover an explicit session or cron toolset list. Pip
  entry-point memory providers ignore `plugins.disabled` in `load_memory_provider`, the warm-up and
  `discover_memory_providers`, and the last imports them in-process even under `plugins.isolation: host`. The desktop
  `PROCESS_ENV_NAMES` still omits `GATEWAY_STATUS_REPORT_URL`, `HERMES_INSTALL_STATE_DIR` and `HERMES_POOL_CLAIM_SECRET`, the
  other launch-only keys, so a named profile's backend loses them when the root `.env` names them.

### 2026-12-15 — the managed-scope hardening is back, and the contract gate keeps it

- **Symptom**: the polaris launcher refused to start this tree. `polaris/launcher.py` requires
  `hermes_cli/managed_scope.py` to declare a module-level literal tuple `MANAGED_SCOPE_CAPABILITIES` holding nine
  names (`REQUIRED_FORK_CAPABILITIES`), and a v1.0.x tree declared none: the behaviours behind them were gone too.
- **Cause**: the v1.0 cutover rebuilt `v1.0-base` from pure `v1.0.0` plus the KEEP units (`NOTES-S6.md:241-256`, "all-or-nothing
  revert wave"), and the managed-scope work was not a KEEP unit. Nothing in the pre-push list, the workflow or the
  updater's gate touched it, so the loss merged cleanly and was found when the launcher refused to boot.
- **Fix**: the pre-cutover units are re-applied onto `v1.0.3`, one signed commit each, in dependency order
  (`git log --grep 'cherry picked from commit'`): `HERMES_MANAGED_STRICT=1` fails closed; `HERMES_MANAGED_DIR` layers under
  `/etc/hermes`; `save_config` keeps the user's own values for managed keys (new fork-only
  `hermes_cli/config_managed_save.py`); the gates that read the raw user config apply the overlay; `security.blocked_features`
  vetoes lazy installs by bare and `platform.` name; `plugins.disabled` takes `fnmatch` patterns; `plugins.allow_user_dir` /
  `user_dir_allowlist` close `<HERMES_HOME>/plugins`; `plugins.toolsets_opt_in`; the dashboard plugin API honors the same
  plugin policy; then the declaration, last, so it is only ever true when everything it names is on the branch. v1.0.3
  already routed `url_safety`, `env_passthrough`, `credential_files` and `apply_terminal_config_to_env` through the
  overlay, so those hunks are upstream's. The fork's env switch (`HERMES_MANAGED_STRICT`) stays separate from v1.0.3's
  explicit `strict=` argument: the env switch fails closed with a last-good fallback, the argument raises raw.
  Where v1.0.3 moved code the change follows it: the toolset resolver is `tools/toolsets.py`, the user/memory plugin
  listing is `plugins/plugin_loader.py::PluginChoice`, and the MCP trust gate is `tools/mcp/policy.py`.
- **Guard**: `CONTRACT_TEST_PATHS` (`hermes_cli/update_contract_gate.py`), the `lefthook.yml` "fork contract gate" line and
  `.github/workflows/fork-contract-gate.yml` now also run `test_managed_scope_capabilities.py`, `test_managed_scope_strict.py`,
  `test_managed_scope_save.py` and `test_dashboard_plugin_user_dir_policy.py` (extended to sixteen paths on 2026-12-16, below);
  `test_update_contract_gate.py` keeps the three lists identical. The capability test fails when a name is removed from the tuple,
  and the other three fail when the behaviour goes.
- **Evidence**: 388 passed, 0 failed, 6 skipped over the 30 managed-scope, plugin-policy, blocked-features, config and
  contract-gate test files; the 7-path contract list is green (`run_contract_gate('.')` -> `(True, '7 path(s) green', '')`,
  978 tests); the polaris launcher's own `_read_fork_capabilities()` reads all nine names and `_check_fork_capabilities()`
  returns `None`. Tests moved to v1.0.3's seams, assertions unchanged: `get_managed_dir` -> `get_managed_dirs` in the cron, env-loader
  and dotenv tests, `url_safety` / `env_passthrough` imports, and the plugin-toolset fixture.
- **Still not true**: the managed leaves in a live `~/.hermes/config.yaml` that the v56->v58 migration dropped are not restored
  by this change; they were restored by hand from each profile's dated backup after `polaris update` (the default profile and
  `migration-worker`), eleven leaves each. Seven provider/session tests that start a child process read the host's real
  `/etc/hermes/config.yaml` (`plugins.allow_user_dir: false`) because `_under_pytest()` is only true inside pytest itself; they
  pass on a host without one. The other capability tests were not in the contract gate when this entry was written; they are
  now (2026-12-16 entry).

### 2026-12-15 — the signed desktop build is produced locally and published to the desktop-ci release

- **Symptom**: the fork's macOS desktop build depended on GitHub-hosted runners (`fork-desktop-signed.yml`);
  they were too contended to rely on, so a push that changed the desktop could sit with no fresh
  `desktop-ci` asset for the Mac to pull.
- **Fix**: `.github/workflows/fork-desktop-signed.yml` is removed and `hermes desktop --publish-local`
  (`hermes_cli/desktop_local_publish.py`, fork-only) does the job on the Mac in its logged-in session:
  - builds the packaged app from the clean checkout at HEAD into a private temp output dir
    (`prepare_source_dependencies`, `pnpm run build`, `pnpm run builder --dir --publish never
    -c.directories.output=<tmp>`; electron-builder kept off the keychain with
    `CSC_IDENTITY_AUTO_DISCOVERY=false`) — the live `apps/desktop/release` app is never the local build;
  - signs inside-out with `desktop.macos_signing_identity` through `_desktop_macos_local_codesign` (the
    same signer, entitlements and hardened-runtime shape the CI step used), then verifies the TCC
    requirement `identifier "com.nousresearch.hermes" and anchor apple generic and certificate
    1[field.1.2.840.113635.100.6.2.6] and certificate leaf[field.1.2.840.113635.100.6.1.13] and
    certificate leaf[subject.OU] = "486RRY789Y"` and the baked stamp commit;
  - zips `Hermes-darwin-arm64-<sha12>.zip` (`ditto -c -k --keepParent`), writes `desktop-ci.json` (commit,
    asset, sha256, size, teamId, builtAt — unchanged shape), creates the `desktop-ci` prerelease if absent
    and uploads zip first, manifest last with `gh release upload --clobber`;
  - waits for the published manifest to be visible, then re-installs strictly through
    `fetch_prebuilt_desktop(..., force=True)` (new `force` skips the on-disk-app reuse) and
    `_refresh_installed_desktop_apps`, so `apps/desktop/release` holds the verified GitHub release
    download and `/Applications/Hermes.app` is refreshed from it (or by the quit watcher when running).
  - `hermes update` needs no manual step: `source_build._build_desktop_product` asks
    `can_publish_local` (fork Mac, signing identity in the unlocked login keychain, `gh` authenticated)
    and, when no published release covers HEAD, runs `publish_local_desktop` instead of a local
    build (falling back to `build_prepared_desktop` on any miss). A docs/Python-only commit is
    still a no-op: `fetch_prebuilt_desktop` reuses the staged release app whose stamp covers HEAD.
- **Evidence**: `tests/hermes_cli/test_desktop_prebuilt.py` + `tests/hermes_cli/test_desktop_local_publish.py`
  — 16 passed on the Mac (the macOS-lane flow test included), 15 passed + 1 platform-skipped on the
  workstation, `test_desktop_build_reuse.py` 2 passed (update path unchanged for non-Mac hosts). Live run on the Mac at
  `db5cfc4b8887`: build and packaging passed, `codesign -dv --verbose=4` shows `Authority=Developer ID
  Application: ADAM MICHAEL DURHAM (486RRY789Y)` / `TeamIdentifier=486RRY789Y`, strict requirement verify
  OK; the released manifest `{"commit":"db5cfc4b888751c8ae76b3da35cb4dc4db409f3d","asset":"Hermes-darwin-arm64-db5cfc4b8887.zip","sha256":"6a2b8dbe4504e5f6bf43f93b742c9533b17490cc51daf4e099e67a3377d696c7","size":150190343,"teamId":"486RRY789Y"}`
  is live at `adurham/hermes-agent/releases/download/desktop-ci/desktop-ci.json`; the pull verified it and
  promoted `apps/desktop/release/mac-arm64/Hermes.app` (stamp commit `db5cfc4b8887…`, `dirty: false`).
- **Still not true**: `/Applications/Hermes.app` was running during the publish, so it still carries
  `de5beeaa3751` until the running quit watcher swaps the staged release app on the next quit; the Mac's
  gateway was not restarted after the manual `git pull`, so its in-memory modules are pre-pull until the
  next `hermes update`. Desktop inputs did not change in this commit, so the released build is the same
  desktop sources as the previous CI-built `de5beeaa3751`; only the commit/stamp differs.

### 2026-12-15 — reload no longer flashes the tail high and then snaps it down

- **Symptom**: right-click a chat tab → Reload blanked the transcript, painted the tail alone top-aligned under
  "Show earlier messages" with a "Scroll to bottom" button, then ~0.5 s later jumped it 1031 px down to the
  bottom. Owner's screen recording, two identical occurrences (t=5.15–6.04 s, t=18.81–19.36 s); sidebar, tab
  strip, composer and footer stayed steady.
- **Cause**: the pane remount resets the render budget to `FIRST_PAINT_BUDGET` (8 units). On a long chat that
  slice is shorter than the viewport, so the restore settle loop read a "stable" `scrollHeight` on its first
  confirming frame, released the `data-session-switching` mask and handed off to the deferred backfill — which
  then prepended the older turns and re-pinned the bottom in view.
- **Fix**: `store/thread-scroll.ts` gains three pure helpers — `transcriptUnderfilled`, `nextTranscriptFillBudget`
  (double, capped at the page budget) and `planThreadSettleStep`; `thread/list.tsx`'s settle loop now checks the
  mounted slice against the viewport while the mask is up and grows it in place (urgent budget fill, not the
  transition backfill) until it fills or the 15-frame cap, and only then releases the mask bottom-pinned. The
  live budget/hidden count come through a render-time ref (`settleFillRef`) because the rAF chain's closure is
  frozen at effect time; the perf path is unchanged where the first paint already covers the viewport.
- **Evidence**: new `thread/list-first-paint-fill.test.tsx` fails on untouched main (`masked.some(groups > 1)` is
  false — the mask lifts on the 1-group first paint) and passes with the fix; `store/thread-scroll.test.ts` adds
  truth tables for the three helpers. `vitest run src/components/assistant-ui/thread src/store`: 403/404 files
  pass; the one failure (`list-restore-composer-resize.test.tsx > a settled bottom target ignores a composer-only
  resize…`, 4560 vs 1000) is the pre-existing baseline failure recorded below. Diff-scoped oxlint clean, desktop
  typecheck shows only the checkout's pre-existing tests-js/bootstrap-installer module errors, code-health clean.
- **Still not true**: a background-tab Reload and a scrolled-up (offset) Reload are covered only by the guards
  (`clientHeight > 0`, bottom-only `underfilled`) and not separately measured in the app; the MacBook `Hermes.app`
  needs a desktop rebuild + reopen to carry the fix.

### 2026-12-15 — a configured macOS signing identity never degrades to ad-hoc

- **Symptom**: macOS kept asking to record the screen for Hermes even though the System Settings toggle showed
  ON. The stored grant was pinned (`cdhash H"d4480e0c…"`) to an older build, so every new `Hermes.app` fell
  outside it.
- **Cause**: an update run over SSH cannot use the Developer ID key — the login keychain is locked in that
  session and `codesign` fails with `errSecInternalComponent` — so `_desktop_macos_relaunchable_fixup` fell back
  to identifier-pinned ad-hoc (then legacy `--deep --sign -`), producing a differently signed app on rebuilds.
- **Fix**: `hermes_cli/main_desktop.py::_desktop_macos_relaunchable_fixup` treats a configured
  `desktop.macos_signing_identity` as mandatory: if signing with it fails, the existing bundle is kept and no
  ad-hoc fallback runs (same refusal shape as the publisher-signed path, #123748, now for every replacement
  target). With no identity configured (CI, local dev) the upstream identifier-pinned ad-hoc and legacy
  fallbacks are unchanged. The Mac's `~/.hermes/scripts/desktop_install_on_quit.py` also refuses to swap an
  ad-hoc staged bundle over a Team-ID-signed install.
- **Evidence**: `tests/hermes_cli/test_gui_command.py` —
  `test_relaunchable_fixup_configured_identity_failure_refuses_adhoc` (configured identity raises → False, only
  the cert attempted, no `--deep --sign -`) and `test_relaunchable_fixup_no_configured_identity_keeps_legacy_adhoc`
  (identity None → legacy path unchanged); publisher-signed refusal and success tests still pass.
- **Still not true**: an SSH-run update that changes desktop inputs now fails its desktop build instead of
  signing, so run those from the logged-in session (in-app Update or the Mac's own terminal).
  `scripts/build-bundle.sh` local test artifacts stay deliberately unsigned.
- **CI build + pull (follow-up, reviewed by Fable)**: `.github/workflows/fork-desktop-signed.yml`
  builds an ad-hoc `Hermes.app` on a GitHub-hosted macOS arm64 runner (`macos-26`, `cancel-in-progress:
  false`, main only), then in its own step imports the Developer ID cert into an ephemeral keychain
  (`security import -x`, no `-A`) from the `desktop-signing` environment secrets
  `HERMES_DESKTOP_CERT_P12_B64` / `HERMES_DESKTOP_CERT_PASSPHRASE` (branch policy: main only), signs
  through the repo's own `_desktop_macos_local_codesign`, verifies the TCC-equivalent requirement
  (`identifier "com.nousresearch.hermes" and anchor apple generic and certificate 1[field.1.2.840.113635.100.6.2.6]
  and certificate leaf[field.1.2.840.113635.100.6.1.13] and certificate leaf[subject.OU] = "486RRY789Y"`),
  and publishes `Hermes-darwin-arm64-<sha12>.zip` + `desktop-ci.json` (commit, asset, sha256, size) to the
  rolling `desktop-ci` release. `hermes_cli/desktop_prebuilt.py` accepts a manifest whose commit is HEAD or an
  ancestor with identical desktop inputs (`_DESKTOP_INPUT_PATHS`), caps the download at the manifest size,
  verifies size/sha256, the same requirement and the baked install stamp, then uses the normal
  stage-and-swap promote; arm64 only; any miss falls back to the local build.
  `tests/hermes_cli/test_desktop_prebuilt.py` covers the gates.

### 2026-12-15 — synced fork onto upstream v1.0.4

- **Symptom**: the fork was on v1.0.3 (`0d1146454c1`); upstream `v1.0.4` (`3158e0779ad`) was 481 commits
  ahead and not merged.
- **Cause**: the v1.0.4 merge touched 1,353 files and overlapped the fork's local surface: `cron/lifecycle_guard.py`
  (upstream independently adopted the fork's "direct run needs an x bit" walk with `by_shell`/`soft` and
  `_read_walk_candidate`), `gateway/session_authority.py` (upstream moved the drain read onto `store.aio`),
  `hermes_cli/config_defaults.py` (upstream's typed `FallbackSection` now owns the approval block), and nine
  desktop files where upstream reworked the same tab strip, thread and projects code the fork touches. A later
  merge of main's transcript-suppression extraction (`89f960a6396`) left one upstream call site on the old name:
  `FloatingComposerSurface suppressOverlay={routeSessionMismatch}`.
- **Fix**:
  - Merge commit `fabdae6ab02` (12 conflicts resolved): `cron/lifecycle_guard.py` keeps upstream's
    `by_shell`/`soft`/`_read_walk_candidate` and re-applies the fork's `_DataSizeRefusal`/`_SCRIPT_SUFFIXES`
    exemption keyed on `not by_shell`; `gateway/session_authority.py` uses
    `store.aio.admissions.list(order='head')`; `on_policy_refusal` moved into `FallbackSection` FIELDS (plus
    `tests/hermes_cli/test_config_schema.py`); desktop keeps `display.new_tab_target`, the main-chat-first fold,
    the thread resize pin and message-row id-swap boundary alongside upstream's per-key single-flight new-tab,
    status filter, archived ordering and low-disk worktree retry.
  - `180329dfbea` — the tap teardown race keeps upstream's `isTransientPortalUnmountError` portal recovery and
    drops the fork's duplicate `isTransientLookupError` pattern; regenerates `apps/shared/src/gateway-contract.openrpc.json`.
  - `784b0f3152a` merges main (`89f960a6396`, the transcript-suppression hook + approval health fixes) into the
    branch; `7a95bda326c` folds the renamed hook into `suppressOverlay={transcriptSuppressed}`, extracts
    `archivedSessionEntries` so `CommandPaletteBody` stays at 300 lines (upstream's archived filter pushed it to
    304), and records a reviewed `FILE_LINES` waiver on `store/session-states.test.ts` (2027 vs 2000; upstream's
    visit-replay regression tests add 56 lines to a 1972-line file).
  - `scripts/fork/foreman_overlay/0005-multi-ref-release-exclusion.patch`: `gate._multi_ref_report` read a
    branch with no remote-tracking tip using a bare `scan_range` call with no verified-release exclusion, so
    `git push origin main merge/v1.0.4` blocked on 15 findings in v1.0.4's own files; the else branch now
    verifies the release for that head (sharing the push's cached upstream listing) and passes `exclude`.
  - `scripts/fork/foreman_overlay/0006-fd-redirection-is-not-a-refspec.patch`: `gate.tokenize` emitted the
    file-descriptor digits of `2>&1` as a positional word, so `git push origin main merge/v1.0.4 2>&1` parsed
    `2` as a refspec and asked a person to approve an unresolvable ref. Unquoted digits against a redirection are
    now absorbed as its descriptor (quoted or escaped digits stay words).
- **Evidence**: Python — approval 3839 passed / 1 skipped; cron lifecycle + script_reader 145 passed;
  `test_lifecycle_guard_datafiles` 13 passed; config schema + fallback 7 passed; gateway admission/authority 14
  passed; `SCHEMA_VERSION` 35 on both sides. Desktop — `message-render-boundary` 16 passed; the 142-file UI
  selection ran 1212/1213 passed, its single failure (`list-restore-composer-resize.test.tsx > a settled bottom
  target ignores a composer-only resize...`, 4560 vs 1000) reproduces identically on untouched main and those test
  files are byte-identical to main (the two timeouts seen in an overloaded earlier run —
  `user-message-edit-gesture.test.tsx` and `list-session-scroll.test.tsx` — pass individually and in normal full
  runs on both trees); command-palette + session-states 125 passed, chat overlay/new-tab/portal/projects 391
  passed; renderer `tsc --noEmit` clean; oxlint clean on touched files; `--only health` 0 blocking / 5 advisory;
  `gen_gateway_contracts.py --check` clean; Foreman overlay 0005+0006 applied and `test_gate.py` +
  `test_many_branches.py` 148 passed.
- **Still not true**: `list-restore-composer-resize.test.tsx > a settled bottom target ignores a composer-only
  resize but still follows transcript growth` fails identically on main (pre-existing, untouched here). The
  `store/session-states.test.ts` `FILE_LINES` waiver (2027 lines vs the 2000 target) stays until the store suite
  is split. The 5 advisory health findings (HX015/HX012 in `gateway/run_idle_exit.py`,
  `persistence/sqlite/_state/repair.py`, `persistence/sqlite/gateway/_hosted_rooms_legacy_import.py` and
  `scripts/desktop_rig/scenarios/stale_goal_dismiss.py`) remain non-blocking and pre-existing. Live
  `hermes-gateway` / `hermes-desktop-serve` and the MacBook app keep running pre-merge code until `hermes update`
  and the MacBook rebuild complete.

### 2026-12-14 — the sidebar's icon rail width is a config key

- **Symptom**: the owner asked whether the collapsed left bar's spacing was configurable — 80px of rail around a
  20px glyph (a 40px button, ~20px of bare strip either side) read as dead space. It was not: the collapsed width was
  the module constant `GLOBAL_NAV_COLLAPSED_WIDTH = 80` in `store/global-nav.ts`, the CSS token `--portal-rail-width:
  5rem`, and three more copies of the same number in `app/shell/titlebar.ts` and `electron/window-chrome.ts`.
- **Why 80**: the native macOS traffic-light cluster (58px of ink) is centred in the rail column, so the strip could
  never narrow without the lights hanging over the Chats panel. `window-chrome.ts::windowButtonPosition` now centres
  the cluster in the live rail (`trafficLightX`), which is what lets the rail be narrower than the lights plus a margin.
- **Fix**: `desktop.nav_rail_width` (whole px, 62..112, default **64**; upstream's 80 is one `hermes config set` away).
  Renderer: `store/nav-rail-width.ts` holds `$navRailWidth` (a `persistentAtom`, so the first paint after a restart
  already has the configured strip instead of snapping 80→64 when the config reply lands) and everything that used the
  constant reads it at call time — `globalNavProgress`, `clampGlobalNavDragWidth`, `$globalNavEffectiveWidth`, the
  `[` toggle, the collapse snap, `aria-valuemin/now`, `portalBandLeadingInset`, and the painted `--portal-rail-width`.
  Electron: `electron/nav-rail-width.ts` scans the same `config.yaml` text the ssh budgets and launch keys come from
  (`desktop:` at two spaces, no YAML parser in the main bundle) and seats the lights at `(width - 58) / 2`, never past
  x = 2. `main.ts` reads it inside the existing pre-window config block: two lines in, two blank lines out, so the
  file keeps its 17,470 lines and its FILE_LINES cap.
- **Evidence**: `src/store/nav-rail-width.test.ts` (clamp/fallback/persistence, and that a collapsed nav paints 64 with
  `globalNavProgress(64) === 0`), `electron/nav-rail-width.test.ts` (YAML scan incl. a same-named key in another
  section, whole-px validation with one warning, and traffic-light x at 80/64/62/40) and
  `src/app/chat/sidebar/nav-rail-width-paint.test.tsx` (the mounted nav publishes `--portal-rail-width: 64px`,
  follows a live change, and clamps at 62 with `aria-valuemin=62`) — 20 tests green; the whole
  `src/app/chat/sidebar` suite (118 files, 1159 tests) still green; renderer + electron `tsc --noEmit` clean on the
  touched files (the four `bootstrap-installer` TS2307s are pre-existing on a tree without that package's deps);
  oxlint clean; `python scripts/check --only health` 0 blocking.
- **Plugin pills**: the plugin destinations' rows carried their own size and a flex-start pin
  (`inline-size: max(rail, native) - 2.5rem`), so once the rail painted wider than the configured number
  they sat left of the core pills. They now inherit the core rule (40px pill, centred), which lands them on
  the same axis at 74 and 80.
- **Traffic-light ink**: macOS draws each button's circle 0.75pt inside its 12pt frame, so symmetric
  *frames* still read lopsided (8.75 left / 7.25 right on the live window). Seat and reserve both compensate
  for the inset; the visible cluster now measures 7.75pt from the window edge and 8.25pt from the divider,
  centres 13.75/36.75/59.75 against a rail centre of 37.0.
- **Traffic lights**: the macOS reserve was `x + 58 + 8`, so the cluster sat 3px from the left edge and 8px
  from the divider. It is now symmetric — `start = x + 58 + x` with `trafficLightX = max(8, (width - 58)/2)`
  — which is exactly how upstream's 80 was built (11 + 58 + 11). The fork's 64 therefore renders a 74px
  rail with the lights 8px in from both sides.
- **Third follow-up (consulted)**: on macOS the rail is not the configured width — `min-inline-size:
  var(--window-native-start)` clamps it to 69px to clear the traffic lights, so any margin derived from
  `--portal-rail-width` is arithmetic on the wrong box. The pill is now a fixed 40px target sized and
  centred against the real box (`width: calc(button + nav-p * (100% - button)); align-self: center`) and the
  wing badge's lead is a percentage of it. Renderer check: rail 69 → pill 40 at 14.5/14.5, icon and badge
  centres on 34.5; 62 → 11/11; 72 → 16/16; 80 → 20/20.
- **Second follow-up**: the rail's insets were absolute (12px canvas + 8px row margin + 18px header), so
  only 80px left a 40px pill centred in it — at 64 the pill collapsed to 24px and its 20px glyph sat 8px right
  of the rail's axis. The row margin and the wing badge's lead now derive from `--portal-rail-width`, and the
  drag outline reads the variable instead of 5rem. Verified in the live renderer (Chromium against the served
  app): 64 → pill 40 at x=12, gaps 12/12, icon and badge centres on 32; 72/80/96 stay symmetric.
- **Follow-up**: `776b4e524f9` makes the fork's 64 the fallback in both TypeScript modules too (renderer constant,
  titlebar mirror, Electron seat). Until then a packaged launch whose config.yaml had no `nav_rail_width` key painted 64
  while seating the lights for 80 — the Python default never reaches Electron's file scan.
- **Still not true**: the *light* is seated from config at app start only — a live `hermes config set` of this key needs
  the app relaunched (the rail itself follows the config reply, the native lights do not move mid-session). The Mac app
  reads its own `~/.hermes/config.yaml` for the lights while the renderer paints from the connected gateway's config,
  so a remote-gateway setup wants the same value in both files. The agent rows in the Chats panel keep their own gap
  between name and chevron; this key sizes the icon rail only.

### 2026-12-13 — Foreman decides a release merge inside its hook budget

- **Symptom**: `git commit` of the staged v1.0.3 merge (4,951 files) was refused after 18 s with 164 findings
  (80 `test-skipped`, 7 `secret`, 77 `test-deleted`), every one in upstream's own files, and nothing said the gate
  had run out of time. A push of the same merge was refused the same way (165 findings: the 164 plus upstream's
  deletion of `website/package.json`, as `check-changed`).
- **Cause**: three leaks of the hook budget in the installed plugin. `detector._makefile_changes` read both sides of
  every changed file (15,071 `git` calls, 43 s) before knowing whether a Makefile was in play.
  `gate._merge_conclusion` read the whole commit against HEAD before looking for a merge, so the
  `rev-list <theirs> --not --remotes` check timed out inside `try_git`, the merge was taken for none, and the
  unfiltered findings came back. `detector.scan_range` with a verified release left only the per-commit scan out and
  still diffed every file the release brought.
- **Fix**: overlay patches `0002` and `0003` in `scripts/fork/foreman_overlay/`. `0002` is the push-gate overlay the
  installed plugin has carried since the v0.23.6 merge (verified upstream release commits leave the per-commit
  secret scan; merge commits are not history-scanned), which had only ever lived in that merge's worktree; hunks
  unchanged, rebased onto `0001`. `0003` lists the base once and reads a file only when a Makefile is in play, looks at
  the merge first (a timeout there is raised, never a partial verdict), and skips a path only when the release changed
  it **and** the pushed commit keeps it exactly as the release published it. Still read in full: files the resolution
  or the fork changed, fork-only files (a fork test the merge deletes stays `test-deleted`), a fork un-skip the merge
  undoes, renames unless both sides qualify, the history of every commit outside the release, commit messages and the
  configured check. A check-file read that ends past the deadline now raises instead of reading as "no such file".
  `apply.sh` checks the series last patch first, applies with no fuzz and has `--dry-run`.
- **Evidence**: on the staged merge `_check_findings` went from 43.3 s / 15,071 git calls to 0.09 s / 14 with the same
  finding; the commit gate from 18.05 s / 164 blockers to ~5.1 s / 0; the push gate on a replica of the merge commit
  from 18.03 s / 164 to ~7.5 s / 0, with the release verified against GitHub. The unpatched code, given unlimited
  time, also ends at 0 findings on v1.0.3 (after 56 s), and both give identical findings on a synthetic merge with
  resolution edits, deletions, renames and Makefile includes. Foreman's own suite at the pin: the same 2
  `test_board.Use` failures on the pin, the installed copy and the patched copy, nothing new.
- **Still not true**: the plugin is a catalog install, so a reinstall replaces the directory and `apply.sh` must be re-run.
  A running gateway or `hermes-desktop-serve` keeps the old modules until it restarts (the gateway restart that loaded
  `0003` is what let this commit pass). The push exclusion needs GitHub reachable to verify the release tag: offline, a
  push of the merge blocks on ~167 findings in about 15 s, close to the budget. An upstream skip marker in a file the
  fork also changed would still block a push; v1.0.3 has none.

### 2026-12-13 — synced fork onto upstream v1.0.3

- **Symptom**: the fork was anchored on `v1.0.0` (`2e0157dd930`), 3,289 commits behind `v1.0.3`
  (`0d1146454c1`, tag `be3ead9c1f2`), with `upstream-release-merge` (`8a14aaa66679`) paused since the Dec 8
  cutover.
- **Cause**: a clean two-parent `--no-ff` merge of `0d1146454c1` onto `origin/main` (`dcd9c845cb2`) touched
  94 overlapping files (81 auto-merged, 13 conflicts), plus downstream drift: upstream's refactored
  `response-group.tsx` added an unkeyed `Unstable_MessageById`, `cron/script_reader.py` moved script
  reads out-of-process to protect SQLite POSIX locks, `gateway/session_usage.py` / `use-statusbar-items.tsx`
  added an idle Nous account gauge fallback, and `apps/desktop/src/i18n` added locale-overlay completeness
  ratchets that tripped on the fork-only `updates.backendStaleBody` key.
- **Fix**: resolved all 13 conflicts and downstream interactions in one merge commit:
  - `agent/turn_context.py`: kept both fork turn-contract and upstream `_finite_completion_*` per-turn reset tuples.
  - `agent/turn_finalizer.py`: recorded `result["interrupt_reason"]` before `_settle_leftover_steer(agent, result)` clears interrupt state.
  - `cron/lifecycle_guard.py` + `cron/script_reader.py`: moved the unexecutable binary data-file prefix check (`is_unexecutable_data_prefix` -> `REASON_SIZE_DATA` / `_DataSizeRefusal`) into `script_reader.py` so no in-process `open()` breaks upstream's SQLite POSIX lock protection; updated `tests/cron/test_lifecycle_guard_datafiles.py` to match v1.0.3's `"larger than the scan can read"` message.
  - `gateway/session_usage.py` + `apps/desktop/src/app/shell/hooks/use-statusbar-items.tsx`: kept `_gauge_owner`, `_account_window_gauge`, and `planGaugeReadout`, and gated upstream's `account_plan_gauge()` / `accountPlanGauge` fallback to Nous/unset providers so Claude/Google AI Ultra sessions never inherit Nous's gauge (with regression tests in `test_local_viewer_usage.py` and `use-statusbar-items.test.tsx`).
  - `persistence/sqlite/authority/_admission_store.py`: kept `QUEUED_HEAD_CLASS_SQL` / `QUEUED_HEAD_ORDER_SQL` / `order=` alongside upstream's `logger = logging.getLogger("hermes_state")`.
  - `tools/browser_use_cli.py`: cleared `_daemon_last_used` / `_daemon_cdp` inside `forget_driven_daemons` and adopted `stop_driven_daemons([daemon_identity(env)])` in `_reload_if_republished`.
  - `portal-session-filter.ts`, `portal-sidebar.tsx`, `settings-manifest.ts`, `updates-overlay-idle.tsx`, `version-details.tsx`: merged imports, ordered `Bot Chat` -> provisional drafts -> ordered chats, kept `backendCommit` alongside upstream's `backendChannel` row and `target` channel wiring.
  - `thread/list.tsx` + `thread/response-group.tsx`: composed `HADESK-620`'s `metrics` / `SCROLL_TARGET_EPSILON_PX` fast path with `ownHeight` + `isOwnThreadScroll`, cleared `applyRestoreRef` when bottom-follow disarms/cancels so delayed `FIRST_PAINT_BUDGET = 8` backfill cannot re-pin a scrolled-up reader, and keyed `response-group.tsx`'s `Unstable_MessageById` with `key={section.ids[0]!}` (drop this key and `patches/@assistant-ui__tap@0.9.8.patch` once upstream updates `@assistant-ui/tap` past the unmount-fiber bug).
  - `apps/desktop/src/i18n/{ar_boot,de,es,fr,ja,ru,zh,zh-hant_boot}.ts` + `locales/_keys.desktop.json`: added translated `updates.backendStaleBody` to all 8 overlays and regenerated `_keys.desktop.json`.
  - `tests/agent/test_turn_contract.py`: removed dead `empty_fallback_restore` mock from `_isolate` (module already absent since v1.0.0).
  - Checked SQLite `SCHEMA_VERSION` (35 on both sides, no migration collision) and `.github/workflows` (`deploy-site`, `desktop-deps-warm`, `docs-search-monitor`, `skills-index` all guard on `NousResearch/hermes-agent`).
- **Evidence**: non-overlap check showed 0 unexpected diffs outside `cron/script_reader.py` and `test_lifecycle_guard_datafiles.py`; `run_contract_gate('.')` -> `(True, '3 path(s) green', '')`; `compileall`, `gen_gateway_contracts.py --check`, `dump_slash_exec_verdicts.py --check`, `dump_desktop_slash_registry.py --check`, `just ruff` (0), `tsc` renderer & electron (0), and `oxlint` all clean; Python suites passed across all contract/cron/usage/turn/browser/config batches (53 files / 1,158 tests with `test_turn_contract` 72/72 & `test_local_viewer_usage` 22/22 green, 25 files / 344 tests, 61 config files / 798 tests); `apps/shared` 30/30 (272 tests), `tests-js` 60/60 (`GIT_CONFIG_GLOBAL=/dev/null` for signing fixtures), `apps/desktop` `build-webapp.mjs --deps-only` & `build:webapp` exit `0`, `electron` 519/519 (with `$__HERMES_TEST_PYTHON` + clean `HOME` for git-signing/downgrade-guard fixtures), `ui`+`ui-node` 2,313/2,315 (`i18n` 33/33 green).
- **Still not true**: `list-restore-composer-resize.test.tsx` and `use-message-stream/delta-flush.test.tsx` fail identically on `origin/main` and are untouched here. Non-English `updates.backendStaleBody` strings are agent translations, not native-reviewed. Live `hermes-desktop-serve`, `hermes-gateway`, and the MacBook `Hermes.app` continue running pre-merge code until landed, `hermes update` finishes, and the MacBook rebuilds. Five code-health ratchets are waived by reviewed comment because upstream's growth landed on top of the fork's local lines: `FILE_LINES` in `thread/list.tsx` (2147 vs 2084 on main), `store/projects.ts` (2004), `types/hermes.ts` (2008) and `gateway/run_notifications.py` (2014) against the 2000 target, and `CC` 23 (22 on main) on `cron/lifecycle_guard._contains_unsafe_gateway_action`; each comes out when the fork's lines move to a fork-only module.

### 2026-12-12 — the tap patch no longer breaks the private Webapp build

- **Symptom**: the `hermes update` that pulled the tap patch finished (`Update complete`) but its Webapp step
  failed: `Update follow-up 'build' did not finish: Webapp build ... ERR_PNPM_PATCH_NOT_FOUND ... Patch file not
  found: .build/webapp-workspace/patches/@assistant-ui__tap@0.9.8.patch`, then `The Webapp stays unavailable until
  hermes webapp rebuilds it`. `pnpm run build:webapp` failed the same way by hand. The TUI, web UI and Desktop
  bundle steps of that update, and the MacBook's bundle build, all passed.
- **Cause**: `patches/@assistant-ui__tap@0.9.8.patch` is named in `pnpm-workspace.yaml` and pinned in the lockfile, so
  every frozen install needs the file. The Webapp builds in a private workspace (`.build/webapp-workspace`) that
  mirrors only the inputs its receipt covers (`webappInputs` in `scripts/build/freshness.mjs`), and `patches/` was
  not one of them. The installs that run in the checkout itself saw the file, which is why only this step failed.
- **Fix**: `patches` joins the Webapp inputs, so it is mirrored into the private workspace and is part of the
  receipt (a patch edit rebuilds). The Dockerfile's two frozen-install stages copy `patches/` too.
- **Evidence**: `node apps/desktop/scripts/build-webapp.mjs --deps-only` fails with `ERR_PNPM_PATCH_NOT_FOUND` on the
  tip that carried the patch and prepares the workspace with this change; a full `build-webapp.mjs` then exits 0 and
  its bundle has no `Tried to unmount a fiber that is already unmounted` (the patched tap) and has the composer host
  audit. In `tests-js/product-builders.test.mjs` the receipt row for `patches/` and the new mirror test both fail
  without the change and pass with it (18 tests).
- **Still not true**: the workstation's served Webapp stays the previous build, marked stale, until the next
  `hermes update` rebuilds it with this change; the auth log shows no browser client using it (only the MacBook
  app, which carries its own bundle). `nix/lib.nix` stages lockfile inputs by an explicit list and its
  `nix/pnpm-deps-hash` was not recomputed, so a Nix build still lacks the patch. The Docker change is by
  inspection only; no image was built here.

### 2026-12-12 — a message row changing its id no longer takes the whole pane down

- **Symptom**: the MacBook app "refreshed" by itself: the open chat jumped back up its history and a second
  text entry box showed up. `desktop.log` carries the same pair from 2026-12-04 to 2026-12-11, 15-25 ms apart:
  `Error: useClientLookup: Key "<id>-assistant" not found`, then `[error-boundary:contrib:workspace]` (or
  `contrib:session-tile:<id>`) `Error: Tried to unmount a fiber that is already unmounted` at `MessageByIdProvider`.
- **Cause**: `@assistant-ui/tap` builds a fiber for each new keyed resource during render and only marks it mounted
  in a later commit effect, yet `useResources`' unmount cleanup walks every fiber in the host's map and
  `unmountResourceFiber` threw for any that never mounted. `TurnRow`'s standalone `Unstable_MessageById` had no
  key, and its row key is deliberately stable across id changes (`row-keys.ts`), so a changed message id re-rendered
  the provider in place. A descendant's lookup then missed, `MessageRenderBoundary` swapped the row for null, and the
  discarded render's never-mounted fiber made the provider's teardown throw. That error is not a lookup race, so the
  row boundary re-threw it to the pane's `ErrorBoundary`, which treats it as transient and remounts the whole
  workspace subtree (scroll state reset, composers rebuilt). The throw also aborted the rest of the host's cleanup
  loop, leaking the subscriptions behind it.
- **Fix**: `patches/@assistant-ui__tap@0.9.8.patch` (pnpm `patchedDependencies`) makes `unmountResourceFiber` a
  no-op for a fiber that never mounted; `TurnRow` keys the standalone message by the id it shows; `MessageRenderBoundary`
  also treats the tap unmount error as a row-local transient; `app/chat/composer/host-audit.ts` writes
  `[composer] duplicate host: ...` to `desktop.log` when one owner has two composer hosts or two visible floating
  hosts exist (diagnostic only, it changes nothing mounted).
- **Evidence**: `thread/message-id-swap.test.tsx` fails on the unpatched tree with the production line
  (`[error-boundary:contrib:workspace] Error: Tried to unmount a fiber that is already unmounted ... at MessageByIdProvider`)
  and passes with the tap patch alone, no key and no boundary change; `thread/message-by-id-keys.test.ts` pins the key
  on every `Unstable_MessageById`; `message-render-boundary.test.tsx` (+1) and `composer/host-audit.test.ts` (3). Over
  `src/components/assistant-ui`, `components/error-boundary`, `app/chat` and `contrib`: 4,190 tests pass, `typecheck` is clean.
- **Still not true**: the duplicate composer was never reproduced. A clean teardown and remount leaves one host in
  tests, so tying it to this loop is a hypothesis until a `[composer] duplicate host` line appears. Which transcript
  change swapped the id on the MacBook was not observed, only that an in-place swap reproduces the logged pair. The
  MacBook also re-ran its boot in the page at 21:10, 21:11, 23:17 (after `ERR_NETWORK_CHANGED` on the 401 re-login)
  and 23:57, which re-hydrates sessions and can move scroll on its own. `list-restore-composer-resize.test.tsx > a
  settled bottom target ignores a composer-only resize...` fails the same way on the unmodified tree (4560 vs 1000)
  and is untouched here. The app on the MacBook changes only after a rebuild and relaunch.

### 2026-12-11 — Google AI Ultra gets a status-bar usage pill like Claude's

- **Symptom**: a chat on `google-ai-ultra` showed no usage pill at all, while Claude's showed "Week 9%".
  `gateway/session_usage.py::_account_window_gauge` only ever read a provider's own percent windows, and the
  Google plugin has no `fetch_account_usage`, so nothing reached the bar.
- **Cause**: Google publishes no usable meter for the Ultra plan's third-party allowance. Probed live on the
  signed-in account: a successful call carries no quota headers, guessed usage routes 404,
  `cloudcode-pa…:retrieveUserQuota` is 403 (needs the cloud-platform scope the plan token lacks), and
  `GET /v1alpha/models/<model>:getUsagePerUserQuota` — the route Google's docs point at — answers
  `200 {}` for all four models, with or without the `User-Agent`/`x-goog-api-client` the contract asks for
  (the same empty reply is reported against oh-my-pi#22437). The plugin docs' "no quota fuel gauge" was right
  for today; the cap is not published either.
- **Fix**: `agent/account_usage_google.py` (new, registered in `_USAGE_FETCHERS` as `google-ai-ultra`). Source 1,
  Google's own `quotaItems` (`remainingPercentage` 0..100, a typed item with none is 0% remaining, `resetTime`)
  from the four models: when present it is a plain "Monthly N%" window with the real reset, never marked
  estimated. Source 2, when the reply is empty: tokens this install sent to the plan over 30 days from
  `session_model_usage` in the root home and every profile (read-only, `model like 'gemini%'` — the `sessions`
  table can keep the plan's billing provider on a switched Claude chat). With no cap that is a bare count
  ("3.1M tok · 30d", cached tokens not counted, no percent); with `google_ai_ultra.allowance_tokens` set it is an
  estimated "~N%" (`cached_token_weight` defaults to 1.0, an upper bound; neither key has a
  `config_defaults.py` entry — that file is at its code-health line cap — so set the cap with
  `hermes config set google_ai_ultra.allowance_tokens <N> --force`). `AccountUsageWindow` gains
  `gauge_text` + `estimated`; `PlanGauge` gains optional `text` / `estimated` / `note` (contract files
  regenerated with the test's interpreter, `run-in-hermes-env`); the bar's label comes from
  `apps/desktop/src/lib/plan-gauge-readout.ts`. Every other provider's gauge dict keeps its exact old shape.
- **Evidence**: `tests/agent/test_account_usage_google.py` (24), `apps/desktop/src/lib/plan-gauge-readout.test.ts`
  (4); the real fetcher on this workstation returns `Gemini 3.1M tok · 30d` (3.1M fresh + 8.2M cached over 47
  calls, 7 ledgers) and the gateway gauge dict carries `text`/`estimated`/`note`; `tsc` shows only the four
  known bootstrap-installer errors, and the 8 `tests/tui_gateway` profile/plugin failures are identical on
  a clean checkout.
- **Still not true**: there is no real percent yet — Google's endpoint answers empty, so the pill is this
  machine's count and not the plan's. Other devices on the plan (MacBook, other clients) are not counted, the
  30-day window is a trailing one rather than Google's rolling-per-account reset, and the cap is whatever the
  owner configures. The first 429 states the real cap in its message (`limit: N tokens per month`) but this change
  does not learn it: that parse lives in the catalog plugin (`error_policy.py`) and would need an overlay.
  Python-side, so a backend restart is needed before the pill appears; the renderer needs the webapp rebuilt.

### 2026-12-10 — the new-tab target is now a setting, defaulting to the Hermes agent

- **Why**: the previous commit hard-coded ⌘T to the Hermes agent. The target is now a real setting:
  `display.new_tab_target` in config.yaml — `"agent"` (default) or `"workspace"` (follow the bot Bot
  Mode has selected, the pre-fork behavior). Also a toggle in Settings → Appearance → Window Layout.
- **Where**: the default lives in `hermes_cli/config_defaults.py` as one line with a trailing note.
  That file sits at its code-health line cap and may only shrink, so the fork's own `lazy_listing`
  comment was re-wrapped by one line to pay for it (the file stays at 3065 lines). `newSessionTabTarget()`
  (`apps/desktop/src/app/chat/new-session-tab.ts`) resolves the key, treating an absent key, an
  unrecognized value, or a not-yet-loaded config record as `"agent"`;
  `useShortcutSessionTab(openNewSessionTile, display)` (`app/chat/use-shortcut-session-tab.ts`) turns
  that into the `session.newTab` handler, and `contrib/wiring.tsx` hands it `configRecord.data?.display`
  (still the one `useKeybinds` line). The hook depends on the resolved target rather than the config
  record, so the callback stays stable across config refetches. The row writes a sparse
  `display.new_tab_target` patch through the shared config cache (`setHermesConfigCache` +
  `saveHermesConfig`), the same path as `display.resume_last_session`. Copy is fork-local in
  `app/settings/new-tab-target-copy.ts` (all nine bundled locales) and the row is in
  `SETTINGS_MANIFEST`, so palette search and deep links reach it (`appearance.new-tab-target`).
- **Evidence**: `new-session-tab.test.tsx` — resolver defaults (`undefined`, `{}`, unknown value →
  `"agent"`; explicit `"workspace"`), the default shortcut creates on the window default while Bot
  Mode points at a bot, the `"workspace"` value restores the bot target, and a config that lands
  after the window opened flips the shortcut without a reload; `settings-manifest.test.tsx` — row
  finds by "new tab" / "bot mode" and draws on Window & layout. Desktop vitest over the new-tab
  test, `app/settings` and `app/hooks`: 133 files / 1079 tests green (1 skipped, not ours); the
  desktop `typecheck` is clean; oxlint shows only the old floating-promise warnings; the
  `tests/hermes_cli/test_config*` and config round-trip tests (4 files, 503 tests) are green, and
  `DEFAULT_CONFIG["display"]["new_tab_target"]` reads `"agent"` from the pushing worktree's own
  interpreter. The first version of this change (callback inline in `wiring.tsx`) was also built
  into `dist-webapp` (sourceHash `ec23e29f…`).
- **Still not true**: the final structure (hook file, one-line wiring) was checked by tests and the
  typecheck, not by clicking through the app; an already-running desktop-serve keeps the old
  defaults in memory until it restarts, but the renderer reads an absent key as `"agent"`, so
  behavior is correct either way; non-English row copy is my translation, not a native review; the
  window must be reloaded, and `dist-webapp` rebuilt, to see the new row.


### 2026-12-10 — ⌘T opened a chat with the selected bot in Bot Mode

- **Symptom**: with a bot selected in the Hermes Agents sidebar, the New-tab shortcut opened another
  chat *with that bot* (its profile) instead of a Hermes-agent session tab.
- **Cause**: the tab-strip "+" and `session.newTab` share one action (`openNewSessionTab`), and its
  Bot Mode branch aims the create at `$workspaceNewSessionTarget` — the selected bot's route.
- **Fix**: `openNewSessionTab` takes `{ target: 'agent' | 'workspace' }`. The ⌘T keybind
  (`session.newTab`) is handed `useShortcutSessionTab`, a new fork-only file
  (`app/chat/use-shortcut-session-tab.ts`) that passes `agent`: that skips the Bot Mode branch and
  creates the ordinary ambient session tab (unlisted, sessions workspace scope, default owner route).
  The strip's "+" still passes nothing and keeps the contextual bot aim. The fork's whole footprint in
  `app/contrib/wiring.tsx` is one import and one `useKeybinds` line; upstream's `openNewSessionTab`
  callback is untouched, because `ContribWiring` sits at the code-health line cap and may only shrink.
- **Evidence**: `app/chat/new-session-tab.test.tsx` drives the real `useShortcutSessionTab` hook: with
  Bot Mode pointing at `new-host/new-profile`, the shortcut creates on `old-host/old-profile` (tile
  `workspaceMode: 'sessions'`, owner = the default route) while the "+" still creates on the bot route,
  and a text check pins which opener reaches `useKeybinds` and which one the strip registers; vitest 7/7
  there and 54/54 with `app/hooks`; the desktop `typecheck` (renderer, electron, e2e, builder) is clean.
  The first version of this fix (same behaviour, callback written inline in `wiring.tsx`) was also
  built into `dist-webapp` (sourceHash `9abba08a…`).
- **Still not true**: the move into the hook file was checked by those tests and the typecheck, not by
  clicking through the app; the running desktop window needs a reload to fetch a rebuilt `dist-webapp`,
  and a packaged app bundle keeps its own copy until repackaged.


### 2026-12-10 — Gemini rejected every request: seedguard rewrote digits inside a thought signature

- **Symptom**: a desktop chat on `google-ai-ultra` / `gemini-4-hydrogen` died with `Gemini rejected the
  request parameters (HTTP 400): The value is invalid for 'input[285].signature'. Expected string,
  corrupt base64` and could not continue.
- **Cause**: seedguard's `llm_request` middleware walks the whole provider request and runs its
  detectors over every string. The one-time-code detector (a 4-8 digit run near words like `otp` or
  `2fa`) matched 3 digits inside the base64 of a replayed `extra_content.google.thought_signature`,
  and the splice put a `[[sg:OTP_…]]` placeholder into it. Gemini checks that blob byte for byte.
  (A literal `...` inside another signature exists only in `request_dump_*.json`: the dump writer's own
  masking, not the wire.)
- **Fix**: seedguard is a catalog plugin, so the fix is the repo overlay
  `scripts/fork/seedguard_overlay/` (patch 0001 is an earlier live edit, now captured; patch 0002 adds
  `signature`, `thought_signature`, `thoughtSignature` and `encrypted_content` to the redactor's skip
  keys, with `tests/test_signature_passthrough.py`), applied with `apply.sh` and loaded into the
  running gateway with its `reload-plugins` verb.
- **Evidence**: that chat's stored history replayed through the live plugin rewrote 7 signatures (one
  Gemini, six Claude thinking signatures, all no longer base64) before the patch and 0 after; the new
  tests fail without the fix (4 failing, the 2 controls pass) and pass with it; the plugin's own suite
  shows the same 7 failures as the pristine pin and no new ones.
- **Still not true**: the original long chat itself has not been re-sent (replaying it is ~450K
  tokens). Since the first write-up a fresh Gemini turn with a tool step completed on
  `gemini-4-hydrogen` (3 calls, no new seedguard events), and the gateway, whose process hosts the
  desktop chat sessions (the Claude SDK helper of a desktop session is its child), restarted at 02:17
  after the patch was written at 22:43, so it imports the patched module. Reinstalling the plugin
  drops the fix until `apply.sh` is run again, and seedguard's own suite has 7 failures at its pinned
  commit. Later the same day (2026-12-11) the owner had seedguard removed from this install: its event
  log held ~94,000 detections in three weeks, almost all false positives (digits near words like
  "code", variable names such as `keys`), and it had caused two outages. The overlay stays in the
  repo for a reinstall, so the fix is dormant until then, and the gateway keeps the plugin's
  chat-inbound hook in memory until its next restart.


### 2026-12-09 — delegation routes were all unroutable after the cutover

- **Symptom**: every `role` on the delegation tool rejected; the gateway log carried 36 model_map
  warnings and `default 'mid-coder' is not an option` on each turn that tried to delegate.
- **Cause**: the cutover migrator emitted `delegation.backends.model_map` options with `id` and
  `model` but no `description`, and v1.0.0 reads options only when both a name and a description
  exist (`advanced-delegation/model_map.py:79`). It skips silently; nothing crashed.
- **Fix**: the 96 authored descriptions from `NOTES-S3.config-migration.yaml` were applied to all
  seven profiles, and `migrate_config.py` now reads `role_descriptions.json` so a re-run cannot
  regress. Re-running it against the pre-cutover backup was checked to reproduce them.
- **Evidence**: `check_plugin_routes.py` → 18 routes, none skipped; the tool's `option` parameter
  carries 18 enum values; `route_task('local-tester')` → `studio-mlx-2` (MLX, effort none) and
  `route_task('mid-coder')` → `ollama-cloud`/`deepseek-v4.1-flash:1017` (effort max); a live child
  (`deleg_0bdcb6ca`) completed in 1.81 s.
- **Still not true**: nothing known — but the same class of failure (an option or key dropped
  without an error) is guarded only by these scripts, not by a test in the tree.

### 2026-12-09 — the foreman commit gate degraded to an approval prompt

- **Symptom**: `foreman: pre_tool_call failed` on commits; the gate silently stopped deciding and
  every commit fell through to a human approval card.
- **Cause**: `foreman/detector.py:1654 compact_notes()` formatted every SARIF note as a finding
  object, but the note list also carries plain error strings — the first string raised
  `AttributeError: 'str' object has no attribute 'location'` inside `gate_command`.
- **Fix**: shape-checked formatter; the fix ships as the repo overlay
  `scripts/fork/foreman_overlay/` (real `diff -u` against the 0.2.1 pin `163097dbc00`, an
  idempotent `apply.sh`, and a README) and is applied to `~/.hermes/plugins/foreman`.
- **Evidence**: mixed input now renders
  `SARIF: 2 note(s), not blocking: could not read the SARIF report x.sarif; rules/a.yml: stale report`
  and the gate decides instead of erroring.
- **Still not true**: a catalog reinstall replaces the plugin directory, so `apply.sh` must be
  re-run afterwards; and a running gateway keeps the old module until it restarts.

### 2026-12-09 — the three desktop plugins were not installed by the cutover

- **Symptom**: `battery-animation-gate`, `statusbar-plan-gauge` and `unfocused-soft-pause` were in
  the audit's PLUGIN set but absent from the machine after cutover.
- **Cause**: the install list covered `~/.hermes/plugins/` only. Desktop plugins load from
  `~/.hermes/desktop-plugins/` and are discovered by the desktop renderer, not by the CLI.
- **Fix**: all three installed with their provenance marker, no `defaultEnabled: false`.
- **Evidence**: each `plugin.js` passes `node --check`, and every SDK symbol they import exists in
  this tree (`apps/desktop/src/sdk/`).
- **Still not true**: installed is not loaded — the renderer rescans only on *Reload desktop
  plugins* or an app restart, and it keeps no on-disk registry, so a shell cannot assert that they
  are live.

## What is local (surface, not a fork of behaviour)

- **Turn contract**: `end_turn` is the only way a turn closes; `turn_final_response_contract`
  enforces it (`agent/end_turn.py`, `agent/turn_final_response_contract.py`), with the scaffolding
  flag on `session_rules/turns.py`.
- **Fallback policy**: a provider fallback is vetoed on a safety refusal, with an anti-flap hold and
  a restore gate (`agent/fallback_*`, `agent/primary_restore_hold`).
- **Request class**: a per-route header for the Claude subscription SDK routes
  (`custom_providers[*].request_class_header`).
- **Kanban**: the settlement write path (`kanban_complete(settlement=, subject=, subject_sha256=)`),
  the host-failure accounting and silent-burst reclassification, the dispatcher hold across a
  restart, the worker-cgroup adoption, the oversized-data-file exemption, and the idle-reaper fixes.
- **Gateway**: queued-head ordering, the restart-when-idle bound and the dispatch hold it drives, the
  plan gauge (`gateway/session_usage.py:plan_gauge` — the producer; the status bar itself is
  upstream's), the boot seat that lifts a restart's ESTOP sentinel (`agent/estop.py` carries the
  restart-token family), and mid-turn machine notices (`push_notice` → the running turn).
- **Desktop**: the tab-strip replay order and reorder-only drags, thread reading position,
  terminal-follows-project, About naming the backend's own commit, the stale-build/stale-backend
  wording, the subagent roster chip, and Bot Chat as the agent's main chat.
- **Managed scope**: the policy layer an administrator pins from `/etc/hermes` (or `HERMES_MANAGED_DIR`) — strict
  mode, layered managed dirs, `save_config` keeping the user's own values, overlay-aware raw config readers,
  `security.blocked_features`, `plugins.disabled` globs, `plugins.allow_user_dir` / `user_dir_allowlist`,
  `plugins.toolsets_opt_in`, and the dashboard plugin API's plugin policy. The fork keeps it because the polaris launcher's
  `REQUIRED_FORK_CAPABILITIES` refuses to start a tree whose `hermes_cli/managed_scope.py` does not declare every name it
  requires in `MANAGED_SCOPE_CAPABILITIES` (eleven are declared; the launcher requires ten of them today); the v1.0
  cutover dropped it and 2026-12-15 put it back. New code lives in fork-only modules where it can
  (`hermes_cli/config_managed_save.py`).
- **Web search**: `plugins/web/claude_code`, a bundled web provider that serves `web.*backend: claude-code` through one
  restricted `claude -p` child per call, so an install whose only trusted vendor is Anthropic has working `web_search` /
  `web_extract`. polaris's managed policy pins that backend; the capability `web-provider-claude-code` and the contract
  gate keep it from being dropped again (2026-12-16 entry).

## What lives outside the tree (plugins)

Agent plugins, `~/.hermes/plugins/` (enabled): `consult`, `skill-pitfalls`, `delegate-context`
(persona briefs + cwd-collision warning), `content-filter-scrub`, `api-call-telemetry`, `gc-tuning`,
`workspace-path-warning`, `s4-kanban-retire`, `s4-kanban-board-pin`; installed but not enabled:
`memory-extraction`. Built copies and their tests are in
`~/sandbox/v1.0.0/plugins-out/`.

Desktop plugins, `~/.hermes/desktop-plugins/`: `battery-animation-gate`, `statusbar-plan-gauge`
(per-provider windows at the right of the status bar), `unfocused-soft-pause` — all ported in this
transition.

Not a plugin: `cc-proxy-mcp` is a standalone stdio MCP bridge for an MCP client config.

Patched in place, with the patch kept here: `foreman` — see `scripts/fork/foreman_overlay/`.

## Known residuals

- The audit left **16 units (~1,591 lines)** without an owner verdict. Several were ported anyway
  (mid-turn notices, the stall reporter, the recall indicator); these were not: pet visuals, the
  plural sash model, solid status dots, subagent-row model fields, decode-only latency history,
  `memory.auto_apply`, and the Nous usage-window fallback keys.
- The settlement audit CLI (~1,600 lines) is not ported.

## Working on it

- Land changes here, never as a live edit in `~/.hermes` or a plugin directory. A change that must
  live in a plugin gets an overlay under `scripts/fork/`.
- `hermes update` is the only update path: it drains, runs the fork contract gate
  (`hermes_cli/update_contract_gate.py` + `lefthook.yml` + `.github/workflows/fork-contract-gate.yml`,
  whose test list is the one thing that must exist in every future merge), and restarts gateway and
  desktop-serve. Never `systemctl` an update by hand.
- Desktop: `source ./activate` pins pnpm (the lockfile enforces it); `.envrc` is `use flake` and this
  workstation has no nix, so `direnv deny .` and ignore its error line.
- Tests: the installed runtime's python with `env -u PYTHONPATH` (the launcher provisions its own
  environment; `scripts/hermes-python` has no pytest).
