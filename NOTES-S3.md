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
