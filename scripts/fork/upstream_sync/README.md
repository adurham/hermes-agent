# Upstream release sync

`sync_upstream_release.py` stages the latest stable `NousResearch/hermes-agent` release in a
dedicated clone (`~/repos/hermes-agent-upstream-sync`, never the live checkout) and classifies
the merge before anything touches `main`.

- **Tier 0 — clean merge.** `--mode report` (the enabled state, default) announces once that the
  tag is ready to land, then repeats daily while it stays unmerged. `--mode land` makes a signed
  merge commit (bot identity `Hermes Upstream Sync <amdnative@gmail.com>`, key
  `~/.ssh/hermes_upstream_sync_signing`), runs `gate.sh`, pushes `HEAD:<target-ref>` (default
  `refs/heads/main`) and verifies the remote ref equals HEAD. A rejected push refetches, re-merges
  and re-gates up to 3 times in the run.
- **Tier 1 — deterministic resolvers.** `RESOLVERS` maps a conflicted path to a resolver; today
  `FORK.md` -> `fork_log` (union both sides' dated `### ` entries, newest first). Any path outside
  it makes the run Tier 2.
- **Tier 2 — anything else.** Also forced when the incoming diff touches a sensitive path
  (`SENSITIVE_PREFIXES`: the gate, `scripts/fork/**`, `.github/workflows/**`, the home-io guard).
  The staging tree stays clean, a handoff file is written under `<state-dir>/handoff/<tag>.md`
  and one Discord line is emitted (repeated every 24h while unresolved).

Hardening carried by the driver:

- Git is always run with `-c core.hooksPath=/dev/null`; the gate command owns every check.
- Staging is cleaned unconditionally at the start (`merge/rebase/cherry-pick/revert --abort`,
  `checkout -f`, `reset --hard origin/<branch>`, `clean -fdq`).
- Only `releases/latest` that is not draft/prerelease, is at least `--min-age-hours` (default 24h)
  old, and is semver-newer than every merged release is considered; a tag whose SHA changes after
  first sighting is refused (`tag-moved`).
- `gate.sh` runs: `run_contract_gate('.')`, `scripts/pre_push.py --base <pre-merge> --head HEAD`
  (ruff/oxlint/tsrs + path guards), and `foreman_scan.py` (Foreman content scan, restricted to
  paths whose merged content differs from the upstream tag).
- The driver logs its own SHA-256 and alerts (daily) when the deployed copy differs from
  `origin/main:scripts/fork/upstream_sync/sync_upstream_release.py`.
- Alerts: unresolved tag states (clean-ready, handoff) and errors repeat every 24h; any success
  clears error keys; `last_success` feeds a 26h stale watchdog.
- `--target-ref` pushes to a throwaway branch (rehearsal); `--allow-sensitive` skips the sensitive
  path rule (rehearsals only); `--tag` overrides releases/latest; `--gate-cmd` overrides `gate.sh`;
  `--state-dir` keeps rehearsal state separate.

Deployment: run `scripts/fork/upstream_sync/deploy.sh` from the fork checkout. It installs the
three files plus `MANIFEST.sha256` into `~/.hermes/scripts/upstream_sync/`; the cron wrapper
`~/.hermes/scripts/upstream_release_sync.sh` runs that pinned copy with `--mode report`.

Rollback note (revert trap): reverting a landed release merge does not remove the tag from
`main`'s ancestry, so the sync would keep recording it as `merged` and later merges would omit
the reverted changes. If a landed release is ever reverted, record it in `state.json` under
`tags.<tag>.reverted` and resolve it by hand before the next release.
