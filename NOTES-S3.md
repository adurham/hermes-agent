# NOTES — S3-delegation-personas

Branch `port-S3`, off `v1.0-base` (`2e0157dd930` == pure v1.0.0).
Units taken from `audit/out/BUILD_MANIFEST.jsonl` where `_slice` is
`S3-delegation-personas` and verdict is `KEEP` / `PLUGIN` / `ADOPT-UPSTREAM`:

| verdict | count | units |
| --- | --- | --- |
| KEEP | 0 | — |
| PLUGIN | 2 | persona prompt injection; cross-session glue (cwd-collision warning) |
| ADOPT-UPSTREAM | 2 | role routing (`delegation.model_by_role` → `model_map`); `delegation.reasoning_effort_by_role` |
| RETIRE | 16 | ignored, as instructed |

One cross-slice requirement outside the unit list is also ported (identity stamps,
see "Cross-slice" below) because the audit assigns it to S3 from S8's KEEP unit.

---

## Unit 1 — persona prompt injection (PLUGIN)

**Ported** → `~/sandbox/v1.0.0/plugins-out/delegate-context/`
(plugin `delegate-context`, persona half; the cwd-collision half is Unit 2).

v1.0.0 has no persona discovery at all (`hermes_cli/persona_library.py`,
`hermes_cli/personas.py` are fork-only), and the fork's system-prompt prefix has
no v1.0.0 home: `_build_child_system_prompt` deliberately builds one identical
prompt per sibling (`agent/subagents/progress.py`) so siblings share a prompt
cache. The plugin instead prepends the brief to `tasks[i].context`, which rides
the child's first user turn — the channel core itself uses for
`child._delegate_context` (`agent/subagents/spawn.py`).

Behaviour kept from the fork (`hermes_cli/persona_library.py`):
* discovery under `get_hermes_home()/personas/**/<name>.md`, name = file stem,
  category = first path segment ("general" at the root);
* YAML frontmatter stripped, body used verbatim;
* `# RUFLO PERSONA: <name> (<category>)` header (the fork's frame);
* unknown/malformed names fall through silently;
* name is validated against `^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$` before the lookup,
  so a model-supplied option cannot walk the tree.

Also carried here because the same unit asks for it: the **`agent_type` →
`option` compat shim** (per-task, top-level batch default, and the single-goal
form). Without it a cutover-day prompt still using `agent_type` is REFUSED by the
backend (`agent/subagents/routes.py::_route_one` refuses an undeclared task
parameter) or silently dropped at the top level (`tools/delegate_task_tool.py`
handler reads named keys only).

Deviation from the unit's `action`: the unit says "context = persona body +
'\n\n' + original context" and cites a ~30-line probe; this port adds the fork's
`# RUFLO PERSONA:` header (preserves the fork's framing, and makes a wrong-persona
child obvious in the transcript) and keeps the body/`---` separator.

**Tests** — `plugins-out/delegate-context/tests/test_persona_injection.py`,
`test_agent_type_shim.py`, `test_plugin_registration.py` (part). Command and
totals: see the final section.
`hermes plugins validate ~/sandbox/v1.0.0/plugins-out/delegate-context` → passes
(manifest, capability probe, declared hooks, private-import scan, security scan).
End-to-end probe through v1.0.0's real dispatcher
(`hermes_cli.plugins._dispatch_pre_tool_call_hooks`): persona block + original
context present on task 0, `agent_type` shimmed on task 1.

---

## Unit 2 — cross-session glue in the spawn path (PLUGIN)

**Ported (cwd-collision warning only)** → same plugin,
`~/sandbox/v1.0.0/plugins-out/delegate-context/`.

The unit's `action` is conditional: "Decide together with slice S2 … **if S2 ships
messaging/visibility as a plugin**, move these integration points into it as
hooks". S2's two units both came out **RETIRE** — `tools/cross_session_transport.py`,
`tools/cross_session_integration.py`, `tools/cross_session_tool.py` and
`tools/agent_messaging_*` are dropped, and S2 says "if he wants the listing/message
tools back, rebuild as a small plugin" but does not build it. So there is no S2
plugin to move the hooks into, and this port builds them in `delegate-context`:

| fork hunk | v1.0.0 seam used |
| --- | --- |
| `spawn.py` cwd-collision scan + `_build_child_system_prompt(cwd_collision_warning=...)` | `pre_tool_call(delegate_task)` `modify`: prepend the WARNING to each `tasks[i].context` |
| `batch.py` `payload["cwd_collision_warnings"]` | `transform_tool_result`: parse the JSON dispatch payload and add the key |
| `cross_session_transport.register_subagent` / `unregister_subagent` | `subagent_start` / `subagent_stop` hooks → plugin-owned SQLite (`<home>/plugin-data/delegate-context/data.db`) |
| `find_cwd_collisions` + `_cwd_overlaps` | copied verbatim in behaviour (prefix containment either direction, both sides normalized) |

**Not ported, because the tools no longer exist:** the `send_to_parent` /
`list_agents` toolset gating in `_build_child_agent` (~50 lines, the unit's
"one hunk with no public hook"). S2 RETIREs `send_to_parent` (0 calls ever) and
`list_agents` (18 calls ever), and v1.0.0 has neither tool, so nothing is gated.
The warning's last sentence therefore no longer says "Check list_agents"; it says
to coordinate before editing. Parent→child steering stays available through
v1.0.0's `delegate_task action=steer`.

**Registry semantics** — per profile (like the fork's `cross_session_registry`),
row = subagent id, child session id, owning session id, cwd, goal, pid,
timestamps. Liveness: `subagent_stop` deletes the row; a row whose pid is gone is
reaped on the next scan; rows older than 12 h are ignored. Own-session children
are excluded from the warning (`owner_session_id`).

**Known gap (recorded, not fixed here):** the registry sees only subagents spawned
by a process that has this plugin loaded. The fork's scan was machine-wide because
every session wrote `cross_session_registry`; that writer (S2's heartbeat) is
retired. The owner-written `session-awareness` plugin (4 profile copies) reads
`cross_session_registry` today and goes blind on v1.0.0 until S2's unit 5
re-points it at the `sessions` table. Once that lands, the same `sessions` read can
widen this warning; until then the warning is real but narrower (a sibling session
running the plugin still shows up).

**Tests** — `plugins-out/delegate-context/tests/test_collision_warning.py`
(16 cases: overlap both directions, unrelated dir, own-session exclusion, dead-pid
reaping, staleness, start→stop lifecycle via the real hook kwargs, warning text
and 5-peer cap, composition with the persona block, result decoration).

---

## Cross-slice — subagent persona/profile identity stamps (S8 dependency, not a unit of this slice)

**Ported as a core patch** (commit below). Required by S8's KEEP unit
("composer subagent roster row: model · persona · profile identity chip"), whose
action (c) says: "S3 must keep the Python stamps (~45 lines: progress.py
`_identity_kwargs` agent_type/profile, spawn.py `child_profile_label`,
child_run.py:524/878, tool_progress.py/methods_subagents.py whitelist) else the
chip shows only the model."

v1.0.0 carries none of it, so "keep" here means add the display stamp back —
**without** re-forking the router. The router stays retired
(`agent_type` is gone from `delegate_task`; `option=` + the advanced-delegation
`model_map` backend own routing). What is stamped is the route's **label**
(`TaskRoute.label`, i.e. the `model_map` option name = the persona name), plus the
profile the child runs under:

| file | change |
| --- | --- |
| `agent/subagents/progress.py` | `child_profile_label(profile_home)`; `_ChildProgressRelay(agent_type=, profile=)`; `_identity_kwargs()` emits both when set; `_build_child_progress_callback(agent_type=, profile=)` |
| `agent/subagents/spawn.py` | `_build_child_agent(route_label=)`, relay gets `agent_type=route_label, profile=child_profile_label(profile_home)`, `child._delegate_agent_type` stamped, `_route_overrides(route)` passes `route.label` |
| `agent/subagents/child_run.py` | registry record gains `agent_type`/`profile`; result entry gains `role`/`agent_type` |
| `tui_gateway/tool_progress.py` | `_SUBAGENT_FIELDS` += `agent_type`, `profile` |
| `tui_gateway/methods_subagents.py` | `_SUBAGENT_SNAPSHOT_FIELDS` += `agent_type`, `profile` |
| `tui_gateway/contracts/events.py` | `SubagentEventPayload` += `agent_type`, `profile` (optional) |
| `tui_gateway/contracts/profiles_vault_complete_foreign_subagents.py` | `SubagentSnapshot` += `agent_type`, `profile` (optional) |
| `apps/shared/src/gateway-contract.generated.ts`, `.openrpc.json` | regenerated (`scripts/gen_gateway_contracts.py`) |

**Deviation, and why it is 2 files beyond the audit's list + 2 generated files:**
the TUI contract gate is strict (`extra_forbidden`). Adding the fields to the two
whitelists alone makes `subagent.list` raise `ContractViolation`, and
`tests/tui_gateway/test_subagent_snapshot.py` fails 4/4. The two contract models
must declare the fields, and their committed generated artefacts
(`apps/shared/src/gateway-contract.*`) must be regenerated byte-for-byte
(`tests/tui_gateway/contracts/test_generated.py`). Those four files belong to S6's
RETIRE unit, which changes nothing, so there is no textual conflict — but the
merger should know S3 touched them.

**Deliberately NOT ported** (the RETIRE halves of the same fork code):
`_live_identity`/`effective_model_fields`, `fallback_active`/`primary_model`/
`model_label`, `mirror_subagent_activity`, `subagent_dock_active`,
`_looks_like_summary_phase`, the `child_agent_ref` weakref, `_child_fallback_events`
/ `_fallback_notice`. Child failover display stays retired per the S3 RETIRE unit
(v1.0.0's `_route_report` still reports `fallback_activated` on the result entry).

**Tests** — `tests/tools/test_delegate_dispatch_identity.py` (new, 8 cases; ported
from the fork's file of the same name). Deviation: the fork's
`TestTurnContextLogIdentity` class is dropped — its `agent_type=%s role=%s`
`conversation turn:` fields are an S1 RETIRE unit, so the assertion would fail on
the merged tree. The two builder/result-entry contracts and a new
`TestProgressRelayIdentity` class replace it.

---

## Unit 3 — role routing: `delegate_task(agent_type=<role>)` → `model_by_role` bundle (ADOPT-UPSTREAM)

**Not ported as code.** The ~700-line fork router (`tools/delegate_tool_routing.py`,
the role hunks in `spawn.py`/`child_run.py`/`delegate_task_tool.py`,
`hermes_cli/personas.py` getters) stays retired; v1.0.0's
`delegation.backend` seam + the already-installed `advanced-delegation` plugin
(`delegation.backend: model_map`) replace it. Nothing to delete on this tree —
none of it exists here — and per PORTER the live config is **not** edited.

**Config migration (owner applies at cutover), generated from the live configs
and validated against the plugin's own parser:**
`NOTES-S3.config-migration.yaml`, one block per profile (default + comma/hub/nest/
ps5/shark/switch-pm). It contains 96 options in total (18 default, 13 × 6 PM) and
every one is accepted by `advanced-delegation`'s `configured_options()`.

Field mapping:

| fork (`delegation.*`) | v1.0.0 (`delegation.backends.model_map`) |
| --- | --- |
| `model_by_role.<r>.model` | `options[].model` |
| `model_by_role.<r>.provider` | `options[].provider` |
| `model_by_role.<r>.base_url` / `api_mode` / `api_key` / `service_tier` | same keys on the option |
| `model_by_role.<r>.fallback: {provider, model}` | `options[].fallback_providers: [{provider, model}]` |
| `model_by_role.<r>.pinned: true` | `options[].fallback_providers: []` (no entry in the live configs uses `pinned`) |
| `reasoning_effort_by_role.<r>` | `options[].reasoning_effort` (see Unit 4) |
| `delegation.model_by_role` | delete |
| `delegation.backend` (unset/`default`) | `model_map` |
| `delegation.backends.model_map.default` | new: `mid-coder` |

Order matters: the list order is the order the calling model sees in the
`option` enum. The generated file keeps the config's own order.

**Prompt/skill migration.** v1.0.0's default backend REFUSES `agent_type` on a
task (`agent/subagents/routes.py::_route_one`: "does not take 'agent_type'"), and
the tool handler drops a top-level `agent_type` silently. Rewrite
`agent_type=<role>` → `option: <role>` **per task** (the fork's "put it on the
CALL" advice is wrong on v1.0.0: a top-level `option` is not read by the schema or
the handler). The 8 owner files that mention it:

1. `software-development/comma-drive-review/SKILL.md`
2. `software-development/parallel-module-build/SKILL.md`
3. `sunnypilot-fork-ops/SKILL.md`
4. `devops/mac-studio-llm-serving/SKILL.md`
5. `devops/home-assistant-control/SKILL.md`
6. `devops/home-assistant-control/references/equipment-manual-review.md`
7. `autonomous-ai-agents/hermes-agent/SKILL.md`
8. `autonomous-ai-agents/hermes-agent/references/background-systems.md`

No cron job or prompt file under `~/.hermes/cron` mentions `agent_type` today
(grep 2026-12-09). The `delegate-context` plugin's shim (Unit 1) covers any
straggler until the rewrite lands, including the single-goal form.

**Built-in `/delegation` command.** Nothing to drop: v1.0.0 has no built-in
`delegation` command (`grep -rn delegation hermes_cli/commands.py` → no hits), so
the plugin's `/delegation` and `hermes delegation` own the name once the plugin is
enabled (it already is in all 7 profiles).

**Fork-only keys to delete with the router** (owned by this unit's `action` plus
sibling RETIRE units, listed here so the cutover is one pass):
`delegation.model_by_role`, `delegation.reasoning_effort_by_role`,
`delegation.auto_route`, `delegation.max_iterations_by_role`,
`delegation.ruflo_path`, `delegation.personas_path`. Keep
`delegation.fallback_providers` only if you want it inherited by un-routed tasks:
every generated option carries its own `fallback_providers`.

**Known behaviour changes** (the unit's `risk`, restated for the cutover):
* until prompts/skills say `option:`, every `agent_type` call is refused (the
  plugin shim softens this while installed);
* `delegation.backend` is single-valued: `model_map` excludes `profile_routes`;
* a role whose primary provider cannot resolve is refused instead of running on
  its fallback bundle (never observed: 0 "Fallback engaged" in any log);
* `orchestrator`/`leaf` spawn-role keys cannot be expressed per option (Unit 4).

---

## Unit 4 — `delegation.reasoning_effort_by_role` (ADOPT-UPSTREAM)

**Folded into the migration above**, no code ported: each role's effort became
`options[].reasoning_effort` in `NOTES-S3.config-migration.yaml`
(`reviewer high`, `jr-coder none`, `mid-coder max`, `sr-coder max`,
`local-researcher xhigh`, `local-tester none`, `local-code-analyzer none`,
`route-reviewer max`, `sonnet-5-5 medium` — see the caveat below; every PM
profile's own levels are preserved per role).

* **`orchestrator`/`leaf` have no per-option home.** The fork used them only for
  children with no persona effort. `delegation.reasoning_effort` is now that
  fallback and is already set: `max` in the default profile, `high` in the 6 PM
  profiles. If you want PM nested orchestrators at the fork's `max`, raise
  `delegation.reasoning_effort` to `max` in those 6 configs.
* **`sonnet-5-5` gains `medium`.** The fork's `_normalize_entry_fields` ignored an
  entry-level `reasoning_effort`, so `model_by_role.sonnet-5-5.reasoning_effort:
  medium` was inert and that route inherited. The generated option honours it
  (`reasoning_effort: medium`, line 121 of the migration file). Delete that line
  if the old inherit behaviour is wanted — this is the only option whose thinking
  level changes.
* Core's `_child_reasoning` by-role branch and the `personas.py` getters/setters
  are fork-only; there is nothing to delete on v1.0.0.

---

## Result

**Ported: 4 / 4 units (0 unported).** Plus one cross-slice core patch the audit
assigns to S3 from S8's KEEP unit.

| # | unit | verdict | outcome | commit |
| --- | --- | --- | --- | --- |
| 1 | persona prompt injection | PLUGIN | plugin half 1 in `plugins-out/delegate-context` | `1c5fec1535e` |
| 2 | cross-session glue (cwd-collision warning) | PLUGIN | plugin half 2, same dir; send_to_parent/list_agents gating not portable (tools retired by S2) | `b71c19aa3e7` |
| 3 | role routing → `model_by_role` | ADOPT-UPSTREAM | config migration generated + validated, notes only | this file / `NOTES-S3.config-migration.yaml` |
| 4 | `reasoning_effort_by_role` | ADOPT-UPSTREAM | folded into the migration, notes only | this file |
| — | persona/profile identity stamps (S8) | cross-slice | core patch + contract + tests | `de03734c6bc` |

### Tests actually run (all from the worktree root)

```
env -u PYTHONPATH <venv>/bin/python -m pytest \
  tests/tools/test_delegate_dispatch_identity.py \
  tests/agent/test_subagent_progress.py \
  tests/tui_gateway/test_subagent_snapshot.py \
  tests/tui_gateway/contracts \
  tests/tools/test_delegate.py \
  tests/tools/test_delegation_profile_route.py \
  ~/sandbox/v1.0.0/plugins-out/delegate-context/tests -q
→ 212 passed
```

Plugin-only run: `pytest ~/sandbox/v1.0.0/plugins-out/delegate-context/tests -q`
→ **30 passed**. `hermes plugins validate
~/sandbox/v1.0.0/plugins-out/delegate-context` → **Validation passed** (manifest,
capability probe, declared hooks, built-in collisions, security scan, no core
override).

Wider neighbour runs, for the record:
* `tests/agent/subagents` → 227 passed, 19 failed — **identical on `v1.0-base`**
  (verified by stash control); the 19 are environment failures (git worktree /
  resumable-sweep storage), not this port.
* `test_delegate.py + test_async_delegation.py + test_delegate_kanban_isolation.py
  + test_delegation_profile_route.py` as one command → 2 failed in
  `test_delegation_profile_route.py`; **the same 2 fail on clean `v1.0-base`**
  with the same order (test-order pollution from the async/kanban modules), and
  the file passes 21/21 on its own on this branch.

### Deviations from the units' `action`

1. **One plugin, not two.** The cross-session unit says to hang its hooks on
   S2's messaging/visibility plugin; S2 RETIREd that work, so there is nothing to
   hang them on. Both halves live in `delegate-context` because v1.0.0
   shallow-merges `modify` directives per top-level key — two plugins both
   rewriting `tasks` would clobber each other rather than compose.
2. **Persona block keeps the fork's `# RUFLO PERSONA:` header** (the unit's
   `action` described body + separator only), and the `agent_type`→`option` shim
   is implemented for all three call shapes (per-task, top-level, single-goal).
3. **Identity stamps touch 4 files beyond the audit's list**
   (`tui_gateway/contracts/events.py`,
   `tui_gateway/contracts/profiles_vault_complete_foreign_subagents.py`, and the
   two regenerated `apps/shared/src/gateway-contract.*` artefacts) because the
   gateway contract gate rejects unknown fields; without them `subagent.list`
   raises `ContractViolation` and 4 snapshot tests fail.
4. **`test_delegate_dispatch_identity.py` drops the fork's turn-context log
   class** (S1 RETIREs those log fields) and gains a progress-relay class.

### Cutover checklist (owner)

1. `cp -r ~/sandbox/v1.0.0/plugins-out/delegate-context ~/.hermes/plugins/` and
   confirm `delegate-context` is in `plugins.enabled` (same home as the 2 persona
   files `~/.hermes/personas/{research/local-researcher,comma/route-reviewer}.md`).
2. Apply `NOTES-S3.config-migration.yaml` per profile; delete the fork keys listed
   in Unit 3. Decide the two open choices: `sonnet-5-5` effort line, and whether
   PM `delegation.reasoning_effort` should rise to `max`.
3. Rewrite `agent_type=` → per-task `option:` in the 8 skill files; start a new
   session (`/new`) so the `delegate_task` schema is rebuilt with the option enum.
4. Re-point the `session-awareness` plugin at the `sessions` table (S2 unit 5) if
   the cross-session announcements are wanted; otherwise the collision warning
   only sees sessions that load `delegate-context`.
