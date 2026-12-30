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
  (`SENSITIVE_PREFIXES`: `scripts/fork/**` and `hermes_cli/update_contract_gate.py`; `.github/**` is
  preserved from the base instead). Upstream-authored guards (`scripts/check*`, `scripts/pre_push.py`,
  `lefthook.yml`) are checked by `candidate_guards.sh`, not held.
  The staging tree stays clean, a handoff file is written under `<state-dir>/handoff/<tag>.md`
  and one Discord line is emitted (repeated every 24h while unresolved).

Hardening carried by the driver:

- Git is always run with `-c core.hooksPath=/dev/null`; the gate command owns every check.
- Staging is cleaned unconditionally at the start (`merge/rebase/cherry-pick/revert --abort`,
  `checkout -f`, `reset --hard origin/<branch>`, `clean -fdq`).
- Only `releases/latest` that is not draft/prerelease and is semver-newer than every merged release
  is considered; a tag whose SHA changes after first sighting is refused (`tag-moved`). The cron
  wrapper passes `--min-age-hours 0`: no age soak — the full-suite regression check below is the
  gate (clean report lands, a regression holds).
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
driver files plus `MANIFEST.sha256` into `~/.hermes/scripts/upstream_sync/`, and the cron wrapper
`upstream_release_sync.sh` beside that directory. The wrapper runs the pinned copy with
`--mode land --min-age-hours 0` in its own 24 GiB scope: a cron worker is capped at 4 GiB, where
the gate's type check is OOM-killed.

Rollback note (revert trap): reverting a landed release merge does not remove the tag from
`main`'s ancestry, so the sync would keep recording it as `merged` and later merges would omit
the reverted changes. If a landed release is ever reverted, record it in `state.json` under
`tags.<tag>.reverted` and resolve it by hand before the next release.

## Automatic landing policy (2026-12-16)

The cron wrapper runs `--mode land`. Land only happens when the pinned directory's `ARMED` file
equals sha256(`MANIFEST.sha256`) — redeploying disarms; re-arm with `scripts/fork/upstream_sync/arm.sh`.
Eligibility: stable semver Releases only; no age soak — the wrapper passes `--min-age-hours 0` and
the full-suite regression check is the gate (clean report lands, a regression holds); at most one
minor line per land; one land per 24h; newer hotfix wait capped at 10 days. `.github/**` is restored to the pre-merge tree inside every merge (deferred
delta reported); fork-controlled tooling (`scripts/fork/**`, `hermes_cli/update_contract_gate.py`) is held for handoff; other conflicts and sensitive hits go to
Tier 2 handoff. Every push is signed with the bot key, verified locally (first-parent commits
against the bot public key), ancestry-checked, and checked on GitHub (`verified: true`). Gate
failures are cached per (tag SHA, main tip, manifest) with at most two attempts. The gate runs in a
scrubbed environment with a process-group timeout and a Foreman canary. A systemd user timer
(`upstream-sync-watchdog.timer`) checks state freshness, manifest, ARMED, origin ancestry and
signature hourly and alerts directly to Discord; breakers disarm landing until re-armed.

## Automatic conflict resolution (Tier 2)

The driver previews the merge with `git merge-tree` (during a soak, and on the land path itself). A Tier-2 preview
(non-sensitive, non-deterministic) writes `<state>/pending_resolution.json` and triggers the
Hermes cron job `upstream-sync-resolve` (job id in `RESOLVER_JOB_ID` beside the deployed driver).
The worker agent works only in `~/repos/hermes-agent-upstream-sync-resolver` via
`~/.hermes/scripts/upstream_sync_resolver_prepare.sh`, resolves only the listed conflicted paths
(reading `FORK.md` for fork intent), never pushes, and packages files with
`~/.hermes/scripts/upstream_sync_resolver_package.py`. The driver accepts a resolution only if
tag/sha/base match, every packaged path is in the conflict set, hashes match, encoding is UTF-8,
and no conflict markers remain; the normal gate still runs before any push. If the base moves,
the resolution is revalidated for the new base or rejected (`resolution-stale`) and re-requested.
Sensitive fork-controlled path changes are held and never sent to the worker.

## Pinned judge and gate sandbox

`gate.sh` runs Foreman on the real merged HEAD with the deployed pinned `foreman_scan.py` and
`foreman_plugin`; then the lockfile source pre-check (stage 2b). It then builds a hybrid "judge"
commit from `$PRE` (base) keeping judge paths
(`scripts/`, `tests/`, `hermes_cli/update_contract_gate.py`, `ruff.toml`, `pyproject.toml`,
`uv.lock`, `setup-hermes.sh`, `activate*`, `lefthook.yml`, `.github`) at base and overlaying the
merged source elsewhere, checks it out detached in the staging checkout, runs the contract gate
and `scripts/pre_push.py --repo . --base $base --head HEAD` on it, then restores the branch.
The driver runs the default pinned gate under `bwrap --unshare-net --unshare-pid`: home is a
tmpfs exposing only the staging repo (rw), a fresh gate work dir, the pinned deploy dir (ro),
`~/.hermes/tools` (ro), the checkout's `~/.hermes/installs/<key>` (ro) and, when the release
changes dependencies, the merged test environment's install directory (ro) whose interpreter is
passed as `UPSTREAM_SYNC_TEST_PYTHON` (the gate's `gate_python` uses it directly, skipping the
activation sync that the merged lockfile's mtimes would otherwise force inside the sandbox);
no `~/.ssh`, no `~/.hermes` config/plugins, no tokens, no network. `--sandbox auto|on|off`
overrides (auto sandboxes the default pinned gate only; custom `--gate-cmd` test commands run
unsandboxed). Dependency-changing releases provision that merged environment during the
regression check (see "Dependency provisioning"); a provisioning failure holds the land instead
of failing the gate closed.

## Candidate guards

`gate.sh` judges a merge with the base copies of `scripts/`, `tests/` and the lint configs, so a
merged `scripts/check*` or `scripts/pre_push.py` never runs there, yet after the land those copies are
the fork's guards for every later commit, push and gate. When the release changes one (or
`lefthook.yml`), `candidate_guards.sh` runs last in the gate, on the merged tree: (1) every guard
file on the base still exists and `lefthook.yml` still wires `scripts/pre_push.py`; (2) the merged
`pre_push.py` (which runs the merged `scripts/check` guards) exits 0 over base..merged. A failure
fails the gate like any other. The guards' own tests run in the full-suite regression check. Not
covered yet: fork-owned bad-input fixtures per guard (a release that rewrites a guard and its test
together is trusted like any other upstream code).

## Machine-account helper, promotion deployers, dead-man

The bot keys live under `/var/lib/upstream-sync/keys` (owned by the `upstream-sync` account) and
are only used by the root-owned `/usr/local/sbin/upstream-sync-land` helper (sudoers rule for
adam): `sign-commit` signs a merge commit and updates staging main, `push` pushes a signed commit
to `refs/heads/main` or `refs/heads/upstream-sync/*` after checking remote main is its parent,
`sign-tag` signs+pushes `<tag>-promoted`. When the private key is absent the driver uses the
helper; tests use `--signing-key` directly. A production land writes `deploy_request.json`; after
`PROMOTE_HOURS` (default 4h) and a verified workstation deploy, the driver promotes the landed
SHA with a signed tag.

`upstream_sync_deploy.py` implements both canary deployers: workstation systemd user service +
15-minute timer acting on the deploy request, and Mac launchd agent every 30 minutes polling the
newest promoted tag (HID idle >= 300s). Both verify signatures, run `hermes update` with a quick
backup, verify HEAD/signature, version, health (`/api/health` commit), an agent turn and (on the
workstation) the sync cron job; failures roll back, mark the SHA rejected and alert Discord.
`adurham/hermes-deadman` holds an hourly Actions workflow that alerts Discord if the watchdog's
heartbeat branch is >3h stale or `last_success` >14h old; the local watchdog pushes the heartbeat
and checks the workflow's last run, so each covers the other.

## Full-suite regression check

The soak window used to run no tests, so it is now the place the suite runs; with no age soak it is
the gate itself. Before a land, once the merge is resolvable (Tier 1, or a Tier-2 resolution is
ready), the driver starts `regress_check.py` as a detached transient
systemd user unit (`upstream-sync-regress-*`, `MemoryMax=24G`, `OOMPolicy=continue`, `Nice=15`;
a unit, not a child, so it never holds the cron wrapper's lock). The worker:

1. clones staging twice (`--no-hardlinks`; staging objects may belong to another account) at the
   pre-merge base and builds the merge in one clone with the driver's own `_merge_and_commit`
   (`sign=False`: same conflict resolution and `.github` preservation, never signed or pushed);
2. runs the whole suite on both trees under bwrap (no network, empty home, only the work dir
   and a disk-backed `/var/tmp` writable): 25 files per pytest process, junit XML per test, and
   any file with a failure is rerun alone;
3. compares per test: a test that passed on the base and is anything else on the merged tree
   (failed, error, skipped, xfailed, crashed, timed out, missing) is a suspect; failures on both
   sides, new tests and tests of files the merge deleted are not;
4. reruns every suspect file (merged twice, base once): passes on any rerun = flaky, fails on the
   base rerun = unstable baseline, otherwise confirmed;
5. writes `state/regress/<tag>__<sha>__<base>__<resolution>/report.json` (verdict `clean`,
   `regression`, `regression-skips`, `incomplete` or `error`); the driver polls it, records it in
   `state.json` under `tags.<tag>.regress` and notifies Discord.

The baseline run is cached per base SHA and test environment (`state/regress/baseline/`, three
kept). A fork commit moves the base and so restarts the check (and re-requests the Tier-2
resolution, a cloud agent run each time: batch commits to main); a check that dies without a report
is retried after 12h. Reports older than 14 days are pruned.

### Blocking, then a shorter soak (`--regress auto`, the default)

`--regress` is `off`, `report` (never gates), `auto` or `enforce`. Two separate switches:

- **Blocking** (`auto` and `enforce`, always on): a land needs a `clean` report for the exact (tag,
  base, resolution). No report starts the check and waits; `regression`/`regression-skips` **holds** the
  land (`status: regression-hold`, Discord alert every 24h); `error`/`incomplete` reports are rerun up
  to three times before they hold too. A hold is keyed to the tag SHA, so a newer patch gets a fresh
  evaluation. `touch state/ack/<tag>__<sha12>` overrides the gate for that one SHA and **demotes** the
  soak shortening below (the clean count restarts). `--tag` runs and rehearsals (`--target-ref`) bypass it.
- **Shorter soak** (`enforce`, or `auto` after graduation): the driver counts each release's latest
  report in `state.json` under `regress_gate.tags` (`error`/`incomplete` say nothing about the release
  and are skipped; a `clean` report only counts when the base run passed at least
  `UPSTREAM_SYNC_REGRESS_MIN_PASS_RATIO` (0.9) of the tests that ran and the merged run is within a point
  of the base, else it is `low-coverage`). When the two newest reported releases are both clean,
  `regress_gate.enforcing` turns on (announced on Discord) and the pre-land soak drops from 72h/7d/14d to
  **24h patch / 48h minor / 7d major**; a major additionally waits for the ack file, the previous land must
  be promoted before the next one, and the hotfix wait cap drops from 10 days to 48h.

A collection error (a module the merged tree can no longer import, an `::tests.pkg.mod` junit row) is
always a regression: the triage never excuses it as release churn. The first full run on v1.0.7 found
exactly this class (see FORK.md 2026-12-20); replaying its stored results against the triage rules
leaves the kanban-parser cluster plus three explained ids.

### Line-age soak

**Not in force from the cron wrapper (owner, 2026-12-29):** the wrapper passes `--min-age-hours 0`,
so there is no age soak — a release lands as soon as the full-suite regression check is clean and
a regression holds it. This section and the soak tables below describe the driver default when it
is run without that flag.

Upstream ships a patch every ~2 days, shorter than the 72h soak, so each newer tag replaced the
candidate and restarted the clock: nothing could land. For a patch or minor bump the soak is now counted
from the first sighting of the **oldest unlanded release in the same minor line** (`state.releases`),
and the newest tag itself must still have been sighted for 24h (`LINE_OWN_MIN_HOURS`) so the regression
check and the conflict resolver had a window on that exact SHA. A moved tag resets its own sighting, so it
still costs a full soak; majors, `--min-age-hours` overrides and rehearsals keep the per-tag rule. The
trade-off is plainly a shorter yank/hotfix exposure per tag (about 24h) when upstream is releasing every
two days; the 24h land gap and minimum release age are unchanged.

### Contract retry

The pinned contract run (`update_contract_gate.CONTRACT_TEST_PATHS`) uses the base copies of `tests/`. A release
that changes an API changes its own tests in the same release, so those fail against the new source. When the
pinned run fails, `contract_overlay.py` rebuilds the judge once with upstream's copy of every `tests/` file the
fork has not modified since the merge base (base blob == merge-base blob) and the merged tree carries
differently (changed, added or deleted), and the contract gate runs again. Green: the gate continues and logs
`gate-notice: contract gate passed only with upstream's updated tests (...)`, which the driver notifies. Red: the
failure stands. Tests the fork modified or added never change, so a fork-owned contract test is never weakened by a
release; a fork-modified test that needs an upstream-changed helper still needs a pre-merge bridge commit.

### Static check

`static_checks.py` (gate stage 3b) runs ruff F821 over the merged, base and tag trees and fails on an
undefined name the merge itself introduces (more hits for the same file and name than base and tag show).
Git merges by hunk, so a fork-only line can use a name a release stopped importing and still merge
cleanly; the contract suite does not see it. Seconds, no tests. Upstream's own tree carries thousands of
F821 hits from runtime-injected names, so the baseline is what base and tag already show, never zero.

## Dependency provisioning

A release that changes dependency inputs (`uv.lock`, `pyproject.toml`, `setup.py`, `pm/**`
for Python; `pnpm-lock.yaml`, `pnpm-workspace.yaml`, any `package.json` for the JS workspace)
gets its own environment rather than borrowing the base one:

- `lockfile_check.py` (gate stage 2b, and before the regression suite) rejects a lockfile that
  adds a git/url/path/non-PyPI/non-npm-registry source neither the pre-merge base nor the
  upstream tag already had, and any lockfile still holding conflict markers.
- Lockfiles are never conflicts for the resolver: a conflicted `uv.lock`/`pnpm-lock.yaml` is
  regenerated from the merged manifests (`uv lock` / `pnpm install --lockfile-only`), seeded
  with the tag's copy; an unconflicted one is checked (`uv lock --check` /
  `pnpm install --lockfile-only --frozen-lockfile`) and regenerated when out of date.
- `provision.py` runs `setup-hermes.sh --runtime-only --test-environment` in the merged
  checkout inside a networked bwrap with an empty home (the checkout rw, its
  `~/.hermes/installs/<key>` rw, `~/.hermes/tools` rw; no `~/.ssh`, no tokens) and reads the
  resulting `__HERMES_TEST_PYTHON` from `pm.environments --format sh`. The sandbox keeps its uv
  and pnpm caches under `~/.hermes/tools` (`uv-python`, `uv-cache`, `pnpm-store`, `pnpm-state`,
  `pnpm-cache`) so a warm store makes it seconds, not minutes.
- pnpm: `pnpm fetch` (networked sandbox) then `pnpm install --offline --frozen-lockfile
  --ignore-scripts --frozen-store` (no network) so the desktop typecheck sees the merged
  dependency set.
- `regress_check.py` runs the base suite on the base env (the staging checkout's) and the merged
  suite on the merged env, and records both interpreters in the report. The driver passes the
  merged interpreter to `gate.sh` (`UPSTREAM_SYNC_TEST_PYTHON`/`HERMES_PYTHON`, with
  `__HERMES_ACTIVATED` unset so `scripts/run_tests.sh` takes its `HERMES_PYTHON` path) and
  installs pnpm for the gate's JS lane.
- Candidate install state directories are garbage-collected to the newest two (current
  candidate + last landed); the base and live checkouts' environments are never registered or
  deleted.
- Provisioning failures are report verdict `provision_error`: the driver retries after 12h,
  alerts only once the failure persists 24h, holds the land after three attempts (`provision-hold`)
  and never treats a failure as a land or a test regression.

Not yet covered: a release whose new dependency cannot be built offline even after `pnpm fetch`
(surfaces as `provision_error`), and a resolver edit that touches test files.

Operational notes: the worker is its own `systemd-run --user` unit (a child would hold the cron
wrapper's flock for hours, and Hermes worker scopes carry a memory cap); the sandbox needs a writable
`/var/tmp` (the suite's conftest) and clones need `--no-hardlinks` (staging objects belong to another
account); one pytest per file costs ~6 CPU-seconds of imports, so files run 25 to a process.
