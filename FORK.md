# This tree

Hermes Agent **v1.0.0** (upstream `1d771997`'s tag) plus a small, audited surface of local
changes. Every local change was re-applied onto the pure tag from the previous fork, one unit per
commit, with its tests; nothing was carried over merely because it existed.

- **Upstream**: `NousResearch/hermes-agent` at `v1.0.0`. `git log v1.0.0..main` is the local surface.
- **Previous fork**: `git tag pre-v1.0-main` (`734e764abad`). It is an ancestor of `main` via
  `git merge -s ours`, so `hermes update` fast-forwards and future upstream merges get `v1.0.0` as
  their merge base. The tag exists for rollback and for `git log v1.0.0..pre-v1.0-main`, which is
  the inventory the audit classified.
- **Audit trail**: `NOTES-S1..S8.md` at this root — per slice: the units kept, the commit that
  carries each, the tests that ran, deviations from the audit's action, and the config keys to set.
  The full manifest (every fork hunk, KEEP/RETIRE/PLUGIN/ADOPT verdict and why) lives in
  `~/sandbox/v1.0.0/audit/` on the workstation.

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
  plan gauge, the boot seat that lifts a restart's ESTOP sentinel (`agent/estop.py` carries the
  restart-token family), and mid-turn machine notices (`push_notice` → the running turn).
- **Desktop**: the tab-strip replay order and reorder-only drags, thread reading position,
  terminal-follows-project, About naming the backend's own commit, the stale-build/stale-backend
  wording, the subagent roster chip, and Bot Chat as the agent's main chat.

## What lives outside the tree (plugins)

`~/.hermes/plugins/` — `consult`, `skill-pitfalls`, `delegate-context` (persona briefs + cwd-collision
warning), `content-filter-scrub`, `api-call-telemetry`, `gc-tuning`, `workspace-path-warning`,
`s4-kanban-retire`, `s4-kanban-board-pin`, plus `memory-extraction` and `claude-code` installed but
not enabled. Built copies and their tests are in `~/sandbox/v1.0.0/plugins-out/`. `cc-proxy-mcp` is a
standalone stdio MCP bridge for an MCP client config, not a Hermes plugin.

## Working on it

- Land changes here, never as a live edit in `~/.hermes` or a plugin directory.
- `hermes update` is the only update path: it drains, runs the fork contract gate
  (`hermes_cli/update_contract_gate.py` + `lefthook.yml` + `.github/workflows/fork-contract-gate.yml`,
  whose test list is the one thing that must exist in every future merge), and restarts gateway and
  desktop-serve. Never `systemctl` an update by hand.
- Desktop: `source ./activate` pins pnpm (the lockfile enforces it); `.envrc` is `use flake` and this
  workstation has no nix, so `direnv deny .` and ignore its error line.
- Tests: the installed runtime's python with `env -u PYTHONPATH` (the launcher provisions its own
  environment; `scripts/hermes-python` has no pytest).
