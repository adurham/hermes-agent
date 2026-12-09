# NOTES — S7 (plugins / build / CI / TUI)

Branch `port-S7`, off `v1.0-base` = pure v1.0.0 `2e0157dd930`. Units are the
`_slice: "S7-plugins-build-ci-tui"` rows of `audit/out/BUILD_MANIFEST.jsonl` with verdict KEEP /
PLUGIN / ADOPT.

| unit | verdict | outcome | commit |
|---|---|---|---|
| `lefthook.yml` + `.github/workflows/fork-contract-gate.yml` | KEEP | ported: gate added as a second pre-push job + fork-only workflow | `136c9670e34f3caf75256c8bcce02da4315d9a13` |
| `plugins/web/claude_code` | PLUGIN | ported out of core to `~/sandbox/v1.0.0/plugins-out/web/claude-code/` (validated, loaded in a scratch home) | none — out of tree by design |
| `scripts/install.sh`, `install.ps1`, `install.cmd` | ADOPT-UPSTREAM | installers left verbatim; runbook below (`HERMES_REPO_URL`) | none |

Counts: **1 KEEP ported, 1 PLUGIN ported, 1 ADOPT recorded, 0 unported.**
Every other S7 unit is `RETIRE` and nothing was taken from it.

Tools used throughout: `env -u PYTHONPATH
/home/adam.durham/.hermes/installs/1ceaac7b2ad6158b/environments/70dd5f75a2e24901ac1a83cf8a4d0e5f/venv/bin/python`
from the worktree root.

---

## 1. KEEP — fork contract gate (`lefthook.yml`, `.github/workflows/fork-contract-gate.yml`)

**Commit:** `136c9670e34f3caf75256c8bcce02da4315d9a13` — 2 files, +86 lines, no other file touched.

- `lefthook.yml`: upstream's pre-push job is **kept** (`fast changed-files lint, typecheck, and
  guards` → `{just} pre-push --from-stdin`, `use_stdin: true`) and the fork gate is added as a
  **second** job in the same `pre-push` list. The `pre-commit` block is untouched (v1.0.0's oxlint
  jobs are already what the fork ran).
- `.github/workflows/fork-contract-gate.yml`: the fork file, with the fork-only guard
  `if: github.repository == 'adurham/hermes-agent'` intact, `on: pull_request` + `push: [main]`,
  `permissions: contents: read`, a per-ref `concurrency` group, and the same
  `./.github/actions/setup-pm` provisioning.
- v1.0.0 compatibility checked, not assumed:
  - `.github/actions/setup-pm` accepts every input the workflow passes (`packages`, `extras`,
    `test-environment`, `prune-python-cache`) — verified in `action.yml`.
  - All 8 extras named (`all, telegram, anthropic, mistral, fal, modal, daytona, parallel-web`)
    exist in v1.0.0's `pyproject.toml`.
  - `scripts/run_tests.sh` exists and takes multiple path roots.
  - `lefthook dump` (lefthook v2.2.1) shows both pre-push jobs in order; a commit in this worktree
    re-synced the hooks from the new file without error.

**Deviations (all comment-level except the pin note):**
- The fork comment named the updater's blocking half as `hermes_cli/update_cmd.py`; the file the
  audit and S6 name is `hermes_cli/update_contract_gate.py`, so the comment now says that.
- `actions/checkout` stays at `v6.0.2` exactly as the fork file has it ("keep as-is" action); the
  rest of the v1.0.0 tree pins `v7.0.1`. Fork-only file, so no merge surface either way.
- One line in each file records that the two fork-only tests below arrive with port-S5.

**Tests run:**
`pytest tests/contracts/authority -q` → **923 passed, 26 skipped** in 69.6 s.
The gate's other two paths do not exist on v1.0.0 yet.

**MUST RECONCILE WHEN port-S5 MERGES.** The gate list is:
```
tests/persistence_sqlite/core/test_queued_head_order_parity.py
tests/contracts/authority
tests/gateway/test_startup_detached_recovery_real_store.py
```
`test_queued_head_order_parity.py` and `test_startup_detached_recovery_real_store.py` are fork-only
and are being ported by the S5 porter on `port-S5` (neither exists in `port-S5` at the time of this
writing either). Until that branch merges, the pre-push gate and the workflow will fail on "file not
found" for those two paths. After the merge, confirm both paths exist and keep them; if S5 drops
either fork persistence patch, replace that path with the surviving contract test (per the unit's
action: `tests/contracts/authority` + a gateway-boot smoke test).

---

## 2. PLUGIN — `claude_code` web provider

**Location:** `~/sandbox/v1.0.0/plugins-out/web/claude-code/` (deliberately NOT in the worktree:
`PLUGIN` units never modify core modules, and the fork copy is not a bundled plugin on v1.0.0).

```
plugins-out/web/claude-code/
├── __init__.py        # register(ctx) -> ctx.register_web_search_provider(ClaudeCodeWebProvider())
├── plugin.yaml        # name: web-claude-code, kind: backend, provides_web_providers: [claude-code]
├── provider.py        # the fork provider, adapted to the public base class
├── README.md          # install / enable / config / test instructions
└── tests/
    ├── conftest.py    # loads the plugin dir by path (hyphenated dir)
    └── test_provider.py  # the fork's 20 tests, re-pointed
```

**Adaptations vs the verbatim fork copy** (`plugins/web/claude_code`, 405 lines):
1. `__init__.py`: `from .provider import ClaudeCodeWebProvider` (was the absolute
   `from plugins.web.claude_code.provider import ...`).
2. `provider.py`: subclass **`agent.web_search_provider.WebSearchProvider`** — the published ABC —
   with `name` / `display_name` properties and `supports_search()` / `supports_extract()`, instead of
   the private `plugins.web._common.BaseWebSearchProvider`.
3. `provider.py`: the five result-shape helpers (`search_ok`, `search_fail`, `extract_fail`,
   `document`, `setup_schema`, ~30 lines) are **inlined** verbatim from `plugins/web/_common.py`,
   because `plugins.web._common` is a private core module (validator rule 9). Shapes are byte-
   compatible with the published contract in `agent/web_search_provider.py`.
4. `scripts/boundary_lint_baseline.json`: **taken from v1.0.0 unchanged** — an out-of-tree plugin is
   not boundary-linted, so the fork's 6 `plugins.web._common` allowance lines are not carried.

Everything else (hardened `claude -p` args, stdin-only query, env stripping, cross-process lock,
process-group kill, org-verify breaker, WebSearch link parsing, WebFetch summarised extract) is the
fork code unchanged.

### Validation output (`hermes plugins validate`)

```
$ env -u PYTHONPATH <venv>/bin/hermes plugins validate \
    /home/adam.durham/sandbox/v1.0.0/plugins-out/web/claude-code
✓ manifest — plugin.yaml parses
✓ manifest fields — name, version, description present
✓ requires_hermes — not declared
✓ config schema — not declared
✓ requires_env — all entries UPPER_SNAKE
✓ oauth — not declared
✓ loadable — entry: __init__.py
✓ python dependencies — none declared
✓ capability probe — register() ran in isolation
✓ declared tools — matches registrations
✓ declared hooks — matches registrations
✓ declared middleware — matches registrations
✓ built-in tool collisions — no tools to check
✓ security scan — safe
✓ no core override — no runtime rebinds of Hermes core
◆ Isolation — runs in the plugin host (plugins.isolation: host)

Validation passed.
```
No warnings. `private core imports` is absent.

### Loaded in a scratch home (functionally, not just statically)

Scratch `HERMES_HOME` (`~/.hermes/cache/scratch/s7-scratch-home`) with the dir at
`plugins/web/claude-code`, `plugins.enabled: [web-claude-code]`, `web.search_backend: claude-code`,
and a fake `claude` on PATH that exits 9 (so any spawn would be visible):

```
provider: <hermes_plugins.web__claude_code.provider.ClaudeCodeWebProvider object at 0x...>
name: claude-code | search: True | extract: True
is_available: True
active search: claude-code
active extract: claude-code
setup schema: {'name': 'Claude Code', 'badge': 'your Claude login · no key', ... 'env_vars': []}
```
No `claude` child was spawned.

### Verbatim copy, for contrast

Same scratch-home placement (`plugins/web/claude-code`), unmodified fork files:
- `hermes plugins validate` passes but prints the private-core-import warning block:
  `__init__.py:3 plugins.web.claude_code.provider.ClaudeCodeWebProvider; provider.py:53
  plugins.web._common.BaseWebSearchProvider; ... document; extract_fail; search_fail; search_ok;
  setup_schema`.
- The **real loader** fails: `Failed to load plugin 'web-claude-code': No module named
  'plugins.web.claude_code'` and `get_provider("claude-code")` returns `None` (the capability probe
  is more forgiving than runtime discovery). This is why the copy had to be adapted.

### Tests

The fork's `tests/plugins/web/test_claude_code_web_provider.py` (20 tests, fake `claude` binary that
asserts argv/stdin/cwd/env, serialization, timeout kill, breaker) moved to
`plugins-out/web/claude-code/tests/` with:
- the fixture loading `provider.py` by path (`from plugins.web.claude_code import provider` no longer
  exists);
- `test_never_auto_selected_by_the_registry_when_unconfigured` rewritten to the user-plugin surface:
  `_ensure_plugins_discovered()` + `register_provider(provider)`, then undo the fixture's
  `_selected` stub and assert the real `_selected()` (empty config) leaves `is_available()` False and
  the registry does not pick it;
- `test_provider_is_discoverable_through_the_registry` → `test_register_entry_point_is_what_discovery_calls`,
  driving `register(ctx)` with a recording ctx (the surface `hermes plugins enable` invokes) plus a
  `get_provider()` check.

```
$ cd ~/sandbox/v1.0.0/port-S7
$ env -u PYTHONPATH <venv>/bin/python -m pytest \
    /home/adam.durham/sandbox/v1.0.0/plugins-out/web/claude-code/tests -q --import-mode=importlib
20 passed in 3.62s
```
`--import-mode=importlib` is required: the plugin directory is itself a package (it has
`__init__.py`) and its name has a hyphen, so pytest's default prepend mode tries to import the
directory as a module named `__init__` before any fixture runs. A `pytest.ini` with the flag in
`addopts` does **not** fix that (tested); the flag must be on the command line. Recorded in the
plugin README.

### Install / opt-in (cutover)

```sh
mkdir -p ~/.hermes/plugins/web
cp -R ~/sandbox/v1.0.0/plugins-out/web/claude-code ~/.hermes/plugins/web/claude-code
hermes plugins validate ~/.hermes/plugins/web/claude-code
hermes plugins enable web-claude-code
```

**Config keys the owner must set (per machine/profile, not in this repo):**
- `web.backend: claude-code` (or `web.search_backend` / `web.extract_backend`)
- optional: `web.claude_code.model` (default `haiku`), `web.claude_code.timeout_s` (default 60;
  extract 2×), `web.claude_code.env` (extra child env, e.g. `NO_PROXY`)
- requires `claude` on PATH, logged in. The provider is explicit-only: having the CLI never routes
  queries on its own.

**Owner decision still open:** the audit could not verify off-host use. The fork's commit message
says it was rebuilt "for use where Anthropic is the only vendor allowed to see queries and URLs" and
FORK.md records the corp MacBook + hlxc templates previously setting
`web.by_provider.<provider>.search_backend: claude-code`. Confirm whether those configs still name
`claude-code`; if no machine does, this plugin can be deleted instead of installed.

---

## 3. ADOPT-UPSTREAM — installers need `HERMES_REPO_URL`

`scripts/install.sh`, `scripts/install.ps1`, `scripts/install.cmd` are **v1.0.0's, unedited**
(the fork's default-URL rebrand is not carried).

At cutover, any installer run on behalf of the fork — new machine, or a **repair that wipes the
checkout** — must be given the fork URL:

```sh
export HERMES_REPO_URL=https://github.com/adurham/hermes-agent.git   # install.sh:23, install.ps1:89
```

Without it, a repair flow that moves a broken `.git` aside and clones fresh (`install.sh` ~:770)
lands on **NousResearch/hermes-agent** and silently drops every fork commit — the 2026-07-25
incident. Passing the value in the launcher / ansible is equivalent. On reruns against an existing
checkout v1.0.0 keeps the recorded origin and only `set-url`s when `HERMES_REPO_URL` is explicitly
set (`install.sh:790-794`), so setting it is safe.

No installer test expectations were changed: `tests/scripts/test_install_sh_stable_default.py:61`
and the other install-script tests assert v1.0.0's upstream default and stay green as-is.

---

## 4. `pyproject.toml` / `uv.lock` — upstream's, with one open risk

Taken from v1.0.0 verbatim (not edited here): `anthropic==0.125.0`. The fork pinned `==0.100.0` as a
"CC OAuth floor".

**Untested risk:** live Claude-Code-OAuth behaviour on `anthropic` 0.125.0 has not been exercised in
this port. The audit verified `client.beta.messages.stream` exposes
`context_management/output_config/speed/betas` on both 0.100.0 and 0.125.0, so the fork's beta-path
mimicry (`_BETA_ONLY_KWARGS` in `agent/anthropic_adapter.py`) should not need the old pin — but that
is a shape check, not a live OAuth run. The owner's daily Claude route is the external
claude-subscription-directsdk plugin, not the `anthropic` SDK extra, so exposure is limited to
machines that set `provider: anthropic` (the MacBooks / hermes-gw-01 dashboard profile).

Also dropped with the file: the fork's `pytest-randomly` / `pytest-cov` / `coverage` dev extras,
`-p no:randomly` and `[tool.coverage.*]`, and the `real_post_swap_handoff` marker (nothing references
it).

---

## 5. Explicitly NOT ported

Named in the slice brief, plus every other `RETIRE` row of the slice — no file from any of them was
touched:

- the **exo provider** (0 sessions all-time) and its `plugin_scratch/exo*` experiments;
- the **a2a patches** (#78007 quick-ack, #80534 trusted proxies, #81003 authz audit) — v1.0.0's
  `plugins/platforms/a2a/` is untouched; the three patches are PR-shaped and belong upstream;
- the **ui-tui subagent fallback display** and the ui-tui UX tweaks (`/effort` alias, composer todo
  board, OSC-8 tolerance);
- the **lint/oxlint baselines** — v1.0.0 already has the newer `run-workspace-checks.mjs`, `justfile`,
  `scripts/ci/lint_baseline.py`, `scripts/ci/oxlint-check.mjs`, `oxlint.config.shared.mts`, etc.;
- the **16 `diag-*.mjs` probes**;
- the remaining RETIRE rows: `scripts/check-unspecced-sdk-mocks.py`, `scripts/sync-fork-branding.py`,
  `scripts/autostash_cleanup.py`, `scripts/gen_xterm_width_fixture.js`, `scripts/hlxc-test.sh`,
  `scripts/update-test/*`, `scripts/ci/docs_drift_baseline.json`, `scripts/check_no_tmp_literals.py`,
  `plugins/platforms/discord` `/submit`, `plugins/platforms/feishu/feishu_audio.py`,
  `plugins/model-providers/{nous,custom,ollama-cloud,router,anthropic}` tweaks,
  `plugins/config_backends/remote`, `plugins/plugin_loader.py` `allow_user_dir`, the `web/` and
  `ui-tui/` type/fixture hunks, `pnpm-workspace.yaml` overrides, the `foreman:allow` markers, and
  `web/src/lib/api-aux.ts`.

---

## Cutover checklist for the owner

- [ ] After `port-S5` merges: verify the gate's two fork-only test paths exist; keep or re-point them.
- [ ] Copy `plugins-out/web/claude-code` into `~/.hermes/plugins/web/claude-code` on each machine
      that needs Anthropic-only web search, then `hermes plugins validate` + `hermes plugins enable
      web-claude-code`.
- [ ] Set `web.backend` (or `search_backend` / `extract_backend`) to `claude-code` there.
- [ ] Export `HERMES_REPO_URL=https://github.com/adurham/hermes-agent.git` for any installer run
      (new machine or checkout repair).
- [ ] Watch the first `provider: anthropic` session on `anthropic==0.125.0` (Claude-Code OAuth).
