# NOTES — S2-tools-memory-messaging

Branch `port-S2`, based on the pure v1.0.0 commit `2e0157dd930` (the `v1.0-base`
ref at branch time; it has since advanced with other slices' merges), worktree
`~/sandbox/v1.0.0/port-S2`. Diff vs the base commit: 5 files (2 source, 2 tests,
this note). Units are the rows of `audit/out/BUILD_MANIFEST.jsonl` with
`"_slice":"S2-tools-memory-messaging"`.

**Result: 2 KEEP units ported (2 commits), 5 plugin dirs shipped under
`~/sandbox/v1.0.0/plugins-out/` (the slice's sixth PLUGIN row — `tools/results.py` —
folds into `content-filter-scrub`), 3 ADOPT-UPSTREAM units recorded as config
migrations, 0 UNPORTED.** Every RETIRE unit in the slice is untouched.

## Commits

| # | unit | commit |
|---|------|--------|
| 1 | `tools/memory_tool.py` — `memory.auto_apply` bypass of the background-review delete gate (G5 only) | `34dca93863b` |
| 2 | `tools/browser_use_cli.py` — harness-daemon idle stop (F2 only) | `a61a4e5ac58` |
| 3 | this file | this commit |

---

## KEEP 1 — `tools/memory_tool.py`: `memory.auto_apply` gate bypass

**Ported** (`34dca93863b`). Only G5 of the 998-line fork delta: when
`memory.auto_apply` is on, `_background_delete_gate` lets an unattended
background-review `patch`/`remove` (single or batch) through to the normal write
path instead of staging it. `memory.write_approval: true` still wins (asking for
approval means approval is required). Unset/invalid → upstream staging.

Fork symptom it prevents: 1,214 background-review consolidations staged and never
reviewed between 2026-09-25 and 10-17; five still pending since 11-13; the user
store reached 99% of its char limit (5,180/5,200) on 12-05. All 7 live profiles set
`memory.auto_apply: true`.

**Files changed**
- `tools/memory_tool.py`: new `auto_apply_enabled()` (reads `memory.auto_apply`
  through `approval.write_approval.write_approval_enabled` +
  `hermes_cli.config.cfg_get`); `_background_delete_gate` returns early when it is
  on. The `wa` import stays where v1.0.0 had it (in the staging `try`), so a
  foreground write does not depend on it.
- `tests/tools/test_memory_tool.py`: `TestAutoApplyBypassesDeleteGate` — 4 gate
  tests (remove / patch / batch apply; `write_approval` precedence) + 3 config
  tests (default off, reads `memory.auto_apply`, loses to explicit
  `write_approval`), retargeted from the fork's `test_write_approval.py` cases.

**Deviation from the unit's `action`:** the action asked to carry the fork's
`auto_apply_enabled()` (~16 lines) into `approval/write_approval.py`. That file is
S6's RETIRE unit ("write_approval_commands.py + approval/write_approval.py … `/memory
show|edit`, conflict-verdict tags, memory.auto_apply switch"), so the helper would
not exist on the merged tree if I kept to my files. I inlined the same logic beside
the gate it bypasses (`tools/memory_tool.auto_apply_enabled()`) — identical
behaviour, file-disjoint. `memory.auto_apply`'s `DEFAULT_CONFIG` entry is also S6's
KEEP unit; this code reads the key with `default=False`, so it works with or
without that default landing.

**Tests run** (worktree root):
```
env -u PYTHONPATH …/venv/bin/python -m pytest \
  tests/tools/test_memory_tool.py tests/tools/test_memory_tool_schema.py \
  tests/tools/test_memory_patch_action.py tests/tools/test_memory_target_contract.py \
  tests/tools/test_write_approval.py tests/tools/test_memory_tool_import_fallback.py -q
→ 187 passed  (test_memory_tool.py alone: 73 passed)
```

**Config the owner must set at cutover:** `memory.auto_apply: true` in all 7
profiles (already set). Do not also set `memory.write_approval: true` — that wins
and restores staging. If the owner would rather review, unset auto-apply and use
`/memory pending` / `/memory approve all`.

---

## KEEP 2 — `tools/browser_use_cli.py`: harness-daemon idle stop

**Ported** (`a61a4e5ac58`). F2 only (227 added lines incl. docstrings; the
behavioural core is the ~130 the unit counted):

- Per-daemon state `_daemon_last_used` / `_daemon_cdp` / `_daemon_calls_in_flight`
  / `_daemons_stopping` + `_driven_daemons_cond`, and `_track_daemon_call()`
  wrapped around the CLI run in `browser_exec`'s dispatch. The call records the
  daemon's `BU_CDP_URL`/`BU_CDP_WS` endpoint and restarts its idle clock when the
  run ends; a call waits out an already-running idle stop for the same daemon.
- `_loopback_cdp()` + `_cdp_endpoint_alive()`: a loopback probe where
  refused/reset means dead Chrome, alive means live Chrome, and a timeout/any other
  OSError means *unknown* (never a stop).
- `stop_idle_harness_daemons(idle_s, now=None, max_idle_s=None)`: stops a daemon
  idle past `browser.inactivity_timeout` **only** when its Chrome is provably gone,
  and a live-Chrome daemon only past
  `browser.harness_daemon_max_idle_seconds` (default 12 h, `<= 0` disables). Never
  stops a daemon with a call in flight; probes outside the lock, then re-checks and
  fences `_daemons_stopping` under the same lock `_track_daemon_call` takes.
- `_daemon_cdp.pop` in `stop_harness_daemons` and `_reload_if_republished`; the
  browser janitor is now started from every `browser_exec` dispatch (the managed
  Chromium route used to be the only one).

Fork symptom it prevents: a long-lived gateway closed each idle Chromium session
after `browser.inactivity_timeout` but never the harness daemon attached to it, so
every `BU_NAME` it ever drove left one immortal `browser_harness.daemon` (holding a
dead CDP socket) for the life of the process — measured four at ppid=1, hours idle,
their spawning gateway still running. The fork's janitor logged
"Stopped 1 idle browser-harness daemon(s)" on ps5-pm at 13:34 and 15:13 on 12-08.

**Files changed**
- `tools/browser_use_cli.py` (above).
- NEW `tests/tools/test_browser_harness_idle_stop.py`: ported F2 subset of the
  fork's `tests/tools/test_browser_harness_orphans.py` (8 tests): real detached
  daemon stopped under a live owner after idle; mid-call never stopped; live Chrome
  never idle-stopped; dead Chrome stopped only past the churn floor; timeout /
  non-refused OSError = unknown; refused = dead; 12 h live-Chrome ceiling; ceiling
  configurable/disableable. Uses a real AF_UNIX daemon + a fake `--reload` CLI.

**Deviations from the unit's `action`:**
1. **Caller wiring.** The action put the sweep call in
   `browser/session_lifecycle.py`'s janitor ("another slice"). That file's unit is
   S6's **RETIRE** ("Browser Use harness daemon exit/orphan/idle cleanup hooks"), so
   the call would never land. Instead this module owns a 30 s ticker
   (`_idle_stop_loop` / `_ensure_idle_stop_thread`, started by the first tracked
   call) that invokes `stop_idle_harness_daemons(browser.inactivity_timeout)` with
   the same cadence — and on every route, not only the managed Chromium one that
   starts the janitor. If the janitor hook is later restored, delete the ticker and
   call the sweep from `cleanup_inactive_sessions` instead.
2. **Config default.** `browser.harness_daemon_max_idle_seconds`'s `DEFAULT_CONFIG`
   entry is S6's RETIRE unit, so it is not added; the key is still read from raw
   config when present and the module default is `DEFAULT_HARNESS_DAEMON_MAX_IDLE_S
   = 43200.0`.
3. **`_reload_daemons` keeps v1.0.0's void return** — the fork's
   failed-reload-requeue was F5-adjacent, so a reload that fails leaves the daemon
   running but forgotten (the next call spawns a fresh one).
4. F1 (`_reap_dead_child`), F3 (durable ownership records + orphan sweep), F4
   (claim-aware exit stop) and F5 (SIGTERM/SIGKILL of a wedged daemon) are dropped
   exactly as the unit instructs.

**Tests run** (worktree root):
```
env -u PYTHONPATH …/venv/bin/python -m pytest tests/tools/test_browser_harness_idle_stop.py -q
→ 8 passed
env -u PYTHONPATH …/venv/bin/python -m pytest \
  tests/tools/test_browser_harness_idle_stop.py tests/tools/test_browser_use_cli.py \
  tests/tools/test_browser_use_cli_owned_daemon.py tests/tools/test_browser_use_harness.py \
  tests/tools/test_browser_harness_default_socket.py tests/tools/test_browser_hardening.py \
  tests/browser -q
→ 461 passed, 4 skipped, 6 deselected
```
(the fork's `tests/tools/test_browser_use_cli.py` change was the F1 reap test — not
ported, so that file is v1.0.0's.)

**Config keys at cutover:** `browser.inactivity_timeout` (already set where
non-default) is the churn floor; `browser.harness_daemon_max_idle_seconds` is
optional (default 43200 = 12 h; 0 disables the ceiling). After cutover, check
`ps` for leftover `browser_harness.daemon` processes after an idle period.

---

## PLUGIN units (built under `~/sandbox/v1.0.0/plugins-out/`, not in core)

None of these modify core. Each has `plugin.yaml`, `__init__.py` (except
cc-proxy-mcp, which is manifest-only by design), a README, and tests where the code
is live. `hermes_cli.plugin_validate.validate_plugin_dir` passes all 15 checks
(including the isolation `register()` probe and declared-tool/hook match) for
`memory-extraction`, `skill-pitfalls`, `consult` and `content-filter-scrub`;
`cc-proxy-mcp` is manifest-only (documented in its README).

| unit | dir | what shipped | tests |
|------|-----|--------------|-------|
| memory-extraction pipeline | `plugins-out/memory-extraction/` | design-complete scaffold: `prompts.py` (fork verbatim), per-instance `buffer.py`, `conflict.py` (verdict semantics + `FactStore` protocol), `extractor.py` (per-turn / pre-compress / session-end / cleanup, caps), `holographic_adapter.py`, `DESIGN.md` (the holographic-provider graft), `register()` that only reserves `auxiliary.memory_extraction` | 12 passed |
| consult tool | `plugins-out/consult/` | full port: `consult` aux task + `consult_<level>` slots (per-call effort), `ctx.llm.complete` call, elision/degenerate/transport guards verbatim, `deadline_floor = auxiliary.consult.timeout` on the registry entry | 18 passed |
| content-filter scrub (+ results trigger patterns) | `plugins-out/content-filter-scrub/` | the fork's `content_filter_scrub.py` byte-for-byte + `transform_tool_result` hook; `scrub_message_content` exported for S1's refusal-retry caller | 7 passed |
| skill_pitfalls tool | `plugins-out/skill-pitfalls/` | tool (`locate_skill` + `skill_search_dirs`, frontmatter strip, section regexes, 12k cap, 1500-char fallback) + an `after_memory` system-prompt nudge | 7 passed |
| CC-proxy stdio MCP bridge | `plugins-out/cc-proxy-mcp/` | `cc_proxy_mcp.py` (byte copy; only the usage docstring repointed to the script path), `mcp.json.example` (one stdio server per connector), README with the 7-entry cutover + unknown-owner check | `py_compile` + `--help` exit 0 |
| results.py bare-MCP result budget | — | dropped: v1.0.0 names MCP tools `mcp__<server>__<tool>`, so `MCP_TOOL_PREFIX='mcp_'` already matches; the scrub half lives in `content-filter-scrub` | — |

Plugin tests, one command:
```
env -u PYTHONPATH …/venv/bin/python -m pytest \
  /home/adam.durham/sandbox/v1.0.0/plugins-out/memory-extraction/tests \
  /home/adam.durham/sandbox/v1.0.0/plugins-out/skill-pitfalls/tests \
  /home/adam.durham/sandbox/v1.0.0/plugins-out/consult/tests \
  /home/adam.durham/sandbox/v1.0.0/plugins-out/content-filter-scrub/tests -q
→ 44 passed
```

**memory-extraction design note (the required integration point):** v1.0.0 accepts
exactly ONE external memory provider (`agent/memory_manager.py`), and provider tools
such as `fact_store` dispatch through `MemoryManager.handle_tool_call`, not the tool
registry. A hook-only plugin therefore cannot write facts. The extractor must live
**inside the holographic provider** (owner fork of itpartypattaya/hermes-plugin-
holographic): per-turn in `sync_turn` (already on the manager's background worker),
pre-compress in `on_pre_compress`, session-end extraction + cleanup in
`on_session_end`; LLM via `ctx.register_auxiliary_task('memory_extraction')` +
`ctx.llm.complete(task='memory_extraction')`; buffer/store bound per instance from
`initialize(hermes_home)` (fixes the fork's process-wide `WarmStore` singleton leak
— the default DB holds 156 extractor-path comma/sunnypilot facts since 12-01); commit
directly (owner's `memory.auto_apply` posture) instead of pending-store replay.
`DESIGN.md` lists the exact provider methods and the core call sites that retire in
other slices (`run_agent.py`, `agent/conversation_compression.py`, `cli.py` +
`hermes_cli/memory_confirm.py`, `gateway/run_shutdown.py`,
`gateway/run_bootstrap.py`).

**Config the owner must set for the plugins:** `plugins.entries.consult.llm` →
`allow_provider_override: true`, `allow_model_override: true`,
`allowed_providers: ["*"]`, `allowed_models: ["*"]` (per-call model/provider
overrides). Enable each plugin under `plugins.entries.<id>.enabled: true`. The
CC-proxy migration is in its README.

---

## ADOPT-UPSTREAM units (notes only — no fork code ported)

### `tools/deferral.py` + `tools/schemas.py` — tool_search core-toolset opt-in

v1.0.0's `tools.tool_search.defer` is the mechanism; the fork's
`defer_toolsets`/`defer_tools`/`keep_eager_tools` are ignored. At cutover, in the
root config **and all 6 profiles**:

1. Append `browser_vault`, `vision_analyze`, `text_to_speech` to
   `tools.tool_search.defer` (the probe showed these are exactly the 3 extra tools
   the fork deferred; with them the v1.0.0 deferred set equals the fork's, diff 0).
2. Delete `defer_toolsets`, `defer_tools`, `keep_eager_tools`.
3. Keep `enabled`, `threshold_pct`, `listing`, `listing_max_tokens`,
   `search_default_limit`, `max_search_limit` — v1.0.0 reads them.

`swarm_run` in `defer_tools` is registered nowhere (dead); `delegate_task` is eager
in both (keep_eager is a no-op). The `'auto'` activation gate and the sticky latch
are unused (enabled=on everywhere). The 9-line `not_deferrable_error` branch follows
S1's end_turn verdict (v1.0.0 has no end_turn tool).

### `tools/registry.py` — `owns_own_deadline` hook

Take v1.0.0 verbatim. The consult plugin declares `deadline_floor = lambda args:
auxiliary.consult.timeout` (900/1800) on its registry entry instead — see
`plugins-out/consult/`. The three `_TOOL_MODULES` lines drop with their plugin
verdicts. The `agent/tool_executor.py:936-981` hook is S1's.

### `tools/web_tools.py` — `web.search_chain` failover

Drop the fork hunks. At cutover:

- Root config: `web.search_backend: searxng` (was `nous`); keep
  `keyless_rescue: true` as the failover (v1.0.0 rescues through the
  exa/parallel/firecrawl/keenable keyless ring).
- The six `-pm` profiles: `web.search_backend: keenable` (first chain hop that
  actually served; they currently also pin `brave-free`, which would win over the
  chain on v1.0.0 and lose the keenable-first route).
- Delete `web.search_chain` from all 7 configs.
- `web.extract_backend: nous` stays (same code path as the fork; rescue serves it).
- If the exact brave-free/ddgs fallback order is required, build it as a
  `ctx.register_web_search_provider` plugin — `agent.web_search_registry` is not in
  `plugin_api.json`.

---

## RETIRE units (untouched, listed for completeness)

`tools/cross_session_*` (registry/inbox/list_agents/machine-wide cwd scan),
`tools/agent_messaging_*` + `gateway/agent_messaging_bridge.py` (0 uses in 30 d;
manifest verdict RETIRE, so not ported — noted here per the brief, not ported as
"trivial"), `tools/calls.py`, `close_terminal_tool`/`read_terminal_tool`,
`deferral`'s fork-only keys (covered above), `discord_tool`, `drive_preview`/
`preview`/`process_manage`/`vision_tools` VS-16 strip, `file_tools`,
`tools/mcp/{discovery,handlers,schema,health,oauth,server_run}`, `memory_auto_feedback`,
`memory_extraction/orphan_sweep.py`, `memory_warm.py`, `skill_manager_guards`/
`skill_manager_tool`, `todo_tool`, `tool_backend_helpers`, `toolsets.py`,
`tts_tool`, `website_policy`.
