# S8-desktop — port notes (branch `port-S8` off pure v1.0.0)

Base `2e0157dd930` (`v1.0-base` == pure v1.0.0). Units: `audit/out/BUILD_MANIFEST.jsonl`, `"_slice": "S8-desktop"`, verdict KEEP / PLUGIN.
The fork's desktop delta was measured against upstream `d98a2edff3`, so each unit was read with
`git diff d98a2edff3 HEAD -- <file>` and rewritten on v1.0.0's structure — no file was checked out from the fork.

## Result

20 units: **17 KEEP ported, 3 PLUGIN ported out of tree, 0 unported**. 136 files' worth of fork churn was
not taken (RETIRE rows: classic sidebar lanes, pet visuals, fixed-zone sash, session-status dots,
diag-*.mjs probes, generated contract pair, perf-capture).

| unit | verdict | commit | note |
|---|---|---|---|
| use-sessions-scope-after-bots | KEEP | `0b59223c484` | restores the chosen gateway scope on leaving Bot Mode |
| first-paint cache flush | KEEP | `8b6c4a1f1e2` | *see log* — commit list below is authoritative |
| tile strip-slot re-adoption | KEEP | `059e5032732` | persisted replay order + insert-time slot resolver |
| session-states replay order | KEEP | `c4fe1787714` | strip order re-synced to the layout tree |
| session-drag reorder-only | KEEP | `d03aaa69064` | no dashed drop-zone overlay for a tab drag |
| 3-arg chrome.tabDrag | KEEP | `ee886e670d5` | tree-group / track-model forward the strip |
| controller main-tab drag | KEEP | (see `git log v1.0-base..HEAD`) | reorder-only + preview binding |
| wiring stack click | KEEP | ” | a sidebar click opens a tab, not a pane replacement |
| turn-close renderer | KEEP | ” | draft replaced by `final_content_replaced` |
| thread reading-position | KEEP | ” | sticky arming, parked anchor, restore forgiveness, unreachable fallback |
| terminal follows project | KEEP | ” | terminal pane enters the sidebar's project |
| About backend commit | KEEP | ” | names the backend's own sha, compares vs `status.currentSha` |
| update-card stale wording | KEEP | ” | names which side is behind |
| composer roster chip | KEEP | ” | model · agentType · profile |
| tile resume guard | KEEP | ” | throws instead of caching an empty hydration |
| Bot Chat sidebar | KEEP | ” | fold-first sort + Bot-Mode click |
| Bot Chat plugin side | KEEP | `9a126053291` | minted chat visible, never swept |
| provider labels | KEEP | `7ba655c161e` | Claude Subscription + Ollama Cloud |
| statusbar plan gauge | PLUGIN | `plugins-out/desktop/statusbar-plan-gauge/` | no v1.0.0 core equivalent |
| unfocused soft-pause | PLUGIN | `plugins-out/desktop/unfocused-soft-pause/` | |
| battery gate | PLUGIN | `plugins-out/desktop/battery-animation-gate/` | |

## Verification (run on the committed tree)

- `source ./activate` (pins pnpm 12.15.0 — the worktree's `pm/lock.json` requires it; a global pnpm fails the install guard), `direnv deny .` (its `.envrc` is `use flake` and the hook floods every command).
- `pnpm install --frozen-lockfile` once in `apps/desktop`.
- `node scripts/typecheck.mjs` → exit 0.
- `pnpm vitest run` over the 18 touched test files → **426 passed** (thread-scroll 21, list-session-scroll 41, session-states 107, turn-close 5, …).

## Deviations from the unit `action` fields

- **turn-close renderer**: `final_content_replaced` is typed locally as `boolean`; the generated contract pair is regenerated at merge (S6 regenerated the shared files). Also wires `message-stream.ts` and `index.ts`, which the unit did not list but the action requires.
- **About**: backend half only — `DesktopVersionInfo.backendCommit` vs `status.currentSha`; `running_sha` / `process_behind` and the client `bundleOutOfSync` half are not ported (v1.0.0's `VersionBundleNotice` covers the client side).
- **composer chip**: the failed-over glyph is not ported (its producer is a RETIRE unit in S3/S8); the chip carries model · agentType · profile, backed by six fields added to `store/subagents.ts`.
- **terminal follows project**: the `persistent.tsx` `isBlurred` hunk is dropped per the unit's action.
- **thread scroll**: `use-thread-resize-pin.ts` carries the resize-pin half; upstream's rewrite had no equivalent.

## Config keys the owner must set at cutover

- `providers.<name>.models.<id>.reasoning_efforts: [low, medium, high, max]` wherever a model's levels are narrower than v1.0.0's default menu (ADOPT unit 22).
- `/effort` is gone: it is `/reasoning <level> [--global]` on v1.0.0 (ADOPT unit 23). Keep v1.0.0's slash tables.

## Pre-existing, not ours

`apps/desktop/src/plugins/hermes-bots/canonical-chat.ts:1029` calls `persistBotMetaSnapshot(...)` without awaiting it. The same line exists at v1.0.0:1030; oxlint reports it as a warning. Left as upstream wrote it.
