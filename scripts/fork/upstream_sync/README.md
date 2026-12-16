# Upstream release sync

`sync_upstream_release.py` stages the latest stable `NousResearch/hermes-agent` release in a
dedicated clone (`~/repos/hermes-agent-upstream-sync`, never the live checkout) and classifies the
merge before anything touches `main`.

- **Tier 0 — clean merge.** `--mode report` (the default) announces once that the tag is ready to
  land. `--mode land` makes a signed merge commit, runs the gate command
  (`--gate-cmd`, else `UPSTREAM_SYNC_GATE_CMD`, else the built-in contract gate
  `run_contract_gate('.')`), pushes `main` and verifies the remote moved. It signs with
  `--signing-key` (default the workstation ed25519 key, path directly, no ssh-agent needed) and
  resolves Tier 1 conflicts itself before committing.
- **Tier 1 — deterministic resolvers.** `RESOLVERS` maps a conflicted path to a resolver; today
  `FORK.md` -> `fork_log` (union both sides' dated `### ` entries, newest first). Any path outside it
  makes the run Tier 2.
- **Tier 2 — anything else.** The staging tree stays clean, a handoff file is written under
  `<state-dir>/handoff/<tag>.md` (state dir defaults to `~/.hermes/cache/upstream_sync`) and the
  handoff is announced once.

The cron contract is silent on a no-op: stdout carries one line per tag state change only,
progress goes to `<state-dir>/sync.log`, and state lives in `<state-dir>/state.json`.

## Running

```sh
# report mode (what the cron job runs)
python3 scripts/fork/upstream_sync/sync_upstream_release.py

# explicit tag / staging tree / state dir (tests and re-runs)
python3 scripts/fork/upstream_sync/sync_upstream_release.py --tag v1.0.5 --repo /path/to/staging

# land mode, once the gate is wired
UPSTREAM_SYNC_GATE_CMD='scripts/run_tests.sh <CONTRACT_TEST_PATHS>' \
  python3 scripts/fork/upstream_sync/sync_upstream_release.py --mode land
```

The staging clone bootstraps itself with `git clone --local` from `~/repos/hermes-agent` (hardlinks,
no network) and points `origin` at the fork and `upstream` at NousResearch. Its `main` is reset to
`origin/main` before every classification, so a stale staging tree cannot influence the verdict.

The cron wrapper is `~/.hermes/scripts/upstream_release_sync.sh` (POSIX sh, runs this script in
report mode); the paused predecessor is `upstream-release-merge` (`8a14aaa66679`).
