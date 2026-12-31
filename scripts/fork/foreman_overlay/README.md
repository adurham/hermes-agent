# Foreman overlay

Foreman is installed from the plugin catalog (`PedValme/foreman`, **0.2.1**, pinned
`163097dbc00`), not as a git checkout: its code lives only in `~/.hermes/plugins/foreman`. An edit
made there is invisible to this repository and is lost when the plugin is reinstalled, so local
fixes live here as patches against that pin and are re-applied with `apply.sh`.

The series is also mirrored as commits in the fork `adurham/foreman`, branch `hermes-overlay`
(tag `hermes-overlay-v1`), based at the same pin — one commit per patch plus the tests — so the
code survives this machine, the patch files and a plugin reinstall.

```bash
scripts/fork/foreman_overlay/apply.sh --dry-run   # apply the series to a scratch copy; the plugin is not touched
scripts/fork/foreman_overlay/apply.sh             # apply; skips patches already in place
```

`FOREMAN_PLUGIN=/path/to/foreman` overrides the target (default `~/.hermes/plugins/foreman`).

The patches are a series: each is a `diff -u` made with the ones before it applied, in name order,
so a later patch may rewrite lines an earlier one added. `apply.sh` therefore finds how much of the
series is in place by unwinding it last patch first on a scratch copy (asking each patch alone would
call 0002 missing once 0003 is in), applies the rest with no fuzz (`-F0`: a hunk lands exactly or the
patch is reported as not applying) and leaves no `.orig` files.

## Patches

| Patch | Fix |
|---|---|
| `0001-compact-notes-handle-plain-strings.patch` | `detector.compact_notes()` formatted every SARIF note as a finding object; the list also carries plain error strings ("could not read the SARIF report …"), so the first string raised `AttributeError: 'str' object has no attribute 'location'` inside `gate_command` — logged as `foreman: pre_tool_call failed`, degrading the commit gate to an approval prompt instead of reporting its findings. Now formats by shape. |
| `0002-verified-upstream-release-exclusion.patch` | The push-gate overlay of the v0.23.6 merge, which the installed plugin has carried since 2026-12-07 but which lived only in that merge's worktree (`~/repos/hermes-v0236-merge/scripts/fork/foreman_overlay/foreman-overlay.patch`); its hunks unchanged, rebased onto 0001. A push leaves out of the per-commit secret scan the history of an upstream release tag that the pinned `https://github.com/NousResearch/hermes-agent.git` lists at the same commit (`gate._verified_upstream_release_commits`; offline, a moved tag or a tag upstream does not list excludes nothing); merge commits are not history-scanned (`--no-merges`: every line a merge puts in the tree is in the final diff); a working directory that still carries an unexpanded `$VAR` is named as such instead of "does not exist". |
| `0003-release-merge-gate-within-budget.patch` | `git commit` and `git push` of an upstream release merge decide inside the hook's 18 s budget, and running out of budget is an error, never a partial verdict. Below. |
| `0004-push-of-several-branches.patch` | A push that publishes more than one branch is read branch by branch instead of asking a person: `--all`/`--branches`, two or more refspecs, a wildcard refspec, `:`/`push.default=matching`, and `remote.<name>.push` in the configuration or after `-c`. Below. |
| `0005-multi-ref-release-exclusion.patch` | A branch in a multi-branch push with no remote-tracking tip is read from the base branch by `_multi_ref_report`'s bare `detector.scan_range` call, which skipped the verified upstream release exclusion: a push of `main` + a merged-release branch blocked on the release's own skip markers/fixtures/deletions (`git push origin main merge/v1.0.4`, v1.0.4 merge). It now verifies the release for that head (sharing the push's cached upstream listing) and passes `exclude` + the note, as the single-branch path does. Below. |
| `0006-fd-redirection-is-not-a-refspec.patch` | `gate.tokenize` flushed a file-descriptor prefix as its own word before `<`/`>`, so `git push origin main merge/v1.0.4 2>&1` parsed `2` as an extra refspec and asked a person to approve `2`, which Foreman cannot resolve to a commit. Unquoted digits written against a redirection are now absorbed as its descriptor and no word is emitted; quoted or escaped digits stay words. Below. |
| `0007-patch-file-skips-marked-by-message.patch` | **Prepared, not active: apply it only after Adam's go.** A `test-skipped` finding in the text of a `.patch` or `.diff` file could never be marked, so no person could allow it: the marker has to sit on the line, and there it changes the patch. A commit-message line `foreman:allow <path>: <reason>` that names the file now marks it. It then waits for `/foreman allow <id>` like any marked finding. Below. |
| `0008-single-branch-push-reads-its-remote-tip.patch` | A push of one branch by commit (`git push origin <sha>:refs/heads/dev`) or of a branch with no upstream configured was read from the base branch (`head@{upstream}` only). In a fork whose prebuilt channel shares no history with main, `base_ref` finds no merge-base, so the whole history was read against the empty tree as one diff (74 MB, 3,932 paths on adurham/sunnypilot's dev); the 18 s hook budget ran out and an ordinary push asked a person to approve what Foreman could not inspect. A new branch at a commit the remote already had was read the same way, so an old, already-pushed skip marker blocked it (and a deleted test was not seen!). Now a single branch plan resolves its destination's remote-tracking tip and reads `tip..head` like the multi-branch path; a new branch reads from the newest remote-tracking branch of that remote already contained in the head. Below. |
| `0009-push-by-url-reads-the-remote-branch.patch` | A push that names the remote by its URL (`git push https://github.com/adurham/sunnypilot.git refs/heads/hu-link:refs/heads/hu-link`) in a clone that never fetched a remote-tracking ref for that branch: `refs/remotes/<url>/<dst>` names no ref, so the branch was read against its configured upstream — the fork's `main`, 409 commits behind (996 files); the 18 s hook budget ran out on `git log -p` and the push asked a person to approve what Foreman could not inspect. Now a URL that spells a configured remote's URL is read as that remote, and a branch with no remote-tracking ref is asked of the remote once with `git ls-remote` (its own 6 s budget); the push reads `tip..head` when that commit is an ancestor of the head (and publishes nothing when it is the head). Offline or unknown: read as before. Below. |
| `0010-push-resolved-by-git-dry-run.patch` | What a push publishes was re-derived from the command text and repo config; seven of the nine overlays before this one fixed one spelling of that step, and the last (0009, a URL-named remote with no remote-tracking ref) still read 409 commits / 996 files against main and lost the 18 s budget. Now the gate asks git itself: the command is replayed with `--dry-run --porcelain --no-verify` (same global options, remote, refspecs, `-c` settings, KEY=VALUE prefix; `GIT_NO_LAZY_FETCH=1`; 6 s deadline) and git's status lines are read (flag, src, dst, old..new): every ref it would update is read old..new (or from what the remote already has of the head); up-to-date, deleted and rejected refs publish nothing; a range over 80 commits is read as the net diff only and says so. Offline / unanswerable: the older parsing path reads the push as before. Below. |

## 0010

Found on 2026-12-30 while pushing `hu-link` from `/mnt/vault/comma/sim-trees/hu-link/wt2` (see 0009). After
0009 the same push was read from `ls-remote`, but the class remained: Foreman predicted git's resolution of
remote, refspecs and old..new from the command text; 7 of the 9 overlays (0002–0006, 0008, 0009) patched a
spelling of that one step, and every new spelling (orphan channels, `sha:dev`, multi-ref, `2>&1`, URL remotes,
missing remote-tracking refs) produced another wrong range → budget gone → approval card. Consult (Fable 5.2,
2026-12-30): "pick D, built as B resolves, C computes: the gate replays the push as a dry run and git tells it
what would be sent ... A pre-push hook is a later backstop, not the gate."

- `_dry_run_push(repo, act)`: replays the command `git <global options as written> push --dry-run --porcelain
  --no-verify <args as written>` with the command's KEY=VALUE prefix in the environment (`GIT_TERMINAL_PROMPT=0`,
  `GIT_ASKPASS=`, `GIT_NO_LAZY_FETCH=1`, `GIT_SSH_COMMAND=ssh -o BatchMode=yes` unless already set), stdin empty,
  own 6 s deadline (skipped when under 3 s of the hook budget is left). Reads git's status lines: `To <url>` then
  `<flag>\t<src>:<dst>\t<summary>` (`' '` fast-forward `old..new`, `'+'` forced, `'*'` new ref, `'='` up to date,
  `'-'` deleted, `'!'` rejected; split at the last `:` because a source may be a path like `HEAD:app.py`). None
  when git cannot answer (offline, auth refused, unresolvable refspec, no destination, out of time): the older
  parsing path reads the push as before.
- `_resolved_push_report`: for every ref git would update, new = `rev-parse` of the source; old = the abbreviated
  `old` of the summary expanded locally, else `ls-remote` of the destination (when another clone pushed what this
  clone lacks); a new ref, or an old tip this clone does not have, is based on `_already_on_remote` / `base_ref`
  as before. old..new is read through `_published_push_report` (the same rebase-aware read). Up-to-date, deleted
  and rejected refs publish nothing (a non-fast-forward push the remote would refuse passes; git fails it itself).
- Commit cap: `rev-list --count old..new` over `PUSH_RANGE_COMMIT_CAP=80` reads the net diff only
  (`detector.scan_range(..., history=False)`, a new parameter) and adds an `out.notes` entry with the count,
  old..new and file count: an approval card that says what was read.
- `Action` keeps `git_globals` (the global options as written) and `env_prefix` (the KEY=VALUE words before the
  command) for the replay.
- The tests that encoded the old "doubt" rule (`git push -f origin topic`, `topic:refs/for/topic`,
  `topic:heads/topic`, `-c push.default=current push`, push.default=upstream/tracking without a force, ...) are
  rewritten: git resolves those; a rejected push passes, a forced push onto main blocks, and only commands git
  cannot answer keep the base-tip reading.

Measured on the real worktree (new head `3e39e27f19` after a later commit): the hu-link push command (URL remote,
no credential helper) went 18 s → card to 0.58–1.8 s → None; the dry run took 0.5 s and resolved
`refs/heads/hu-link ab105e98b8..3e39e27f19`.

Tests: `tests/0010-push-resolved-by-git-dry-run-tests.patch` applies on top of the 0004–0009 test patches; it
adds `PushResolvedByGitItself` (5 tests: the gate's dry run changes no ref; a blob:none partial clone resolves
without fetching anything; over the commit cap the net diff is read and a note says so; a rig over the cap still
blocks as `test-deleted`; a push git cannot answer falls back to the parsing path) and rewrites the
`BranchThatFollowsTheBase` "doubt" tests. With the series applied: `test_gate`, `test_many_branches`,
`test_detector` 250 passed; the suite without the host-adapter files 540 passed, 1 skipped (the host files fail
as before, with and without the patch).

## 0009

Found on 2026-12-30 on the `hu-link` worktree (`/mnt/vault/comma/sim-trees/hu-link/wt2`): the delegate ran
`git -C ... push https://github.com/adurham/sunnypilot.git refs/heads/hu-link:refs/heads/hu-link` (token in a
`-c credential.helper=...`) and Foreman answered with an approval card ("could not inspect `git push`"). The
branch's configured upstream is `adurham/main` (`branch.hu-link.merge = refs/heads/main`), 409 commits behind the
head, 996 files. The push named the remote by URL, so the 0008 path's `refs/remotes/<remote>/<dst>` was
`refs/remotes/https://github.com/adurham/sunnypilot.git/hu-link` — no ref — and the clone never had
`refs/remotes/adurham/hu-link` (the branch went to GitHub by URL, which writes no remote-tracking ref, and no fetch
ran since). Reading fell back to `upstream`, `_other_remote` found no tip either, and `base_ref` returned
`adurham/main`: `scan_range` over 409 commits, `git log -p --cc` timed out at the 18 s hook budget (0.1 s for the
correct `0c655fdbfd..ab105e98b8`, no findings). In the same minutes git itself segfaulted six times (23:01:48 to
23:03:01, `segfault at 0 ip ... in git[1e2f90]`, the error text of the screenshot: "inflate: data stream error")
and the pack read back wrong bytes once — a separate, unexplained box-level crash storm (crash dumper armed);
the timeout this patch removes reproduced reliably afterwards.

- `_repo_identity(url)`: one form for a remote URL across `git@host:path`, `https://`, `ssh://` (host lower,
  `.git` stripped, port dropped) and realpath for a local path.
- `_named_remote`: a remote the clone has with a URL is itself; a URL that spells a configured remote's URL
  resolves to that remote, so `refs/remotes/<name>/<dst>` is read (`adurham` here) and the report names it.
- `_remote_branch_tip`: `git ls-remote <remote> refs/heads/<dst>` with its own 6 s budget (skipped when under 4 s
  of the hook budget is left), only when the branch has no remote-tracking tip; used when the commit it names is
  in the clone (`cat-file -t` = commit) and an ancestor of the head (`_published_push_report`); equal to the head
  publishes nothing (None); anything else falls back to the old read.

Measured on the real worktree with the patch: the exact command went from 18.0 s → approval card (`git log` timed
out) to 1.3 s → None (the remote's hu-link branch is at the head; the pre-push range scans clean in 0.1 s).

Tests: `tests/0009-push-by-url-reads-the-remote-branch-tests.patch` applies on top of the 0004-0008 test patches;
it adds `PushNamedByURLReadsTheRemoteBranch` to `tests/test_gate.py` (3 tests: a branch pushed by URL is read from
the branch the remote has — blocked as `test-skipped` on the commit before this one; what the URL push adds is
still refused as `test-deleted`; URLs and remote names spell the same repository). With the series applied:
`test_gate`, `test_many_branches`, `test_detector` 245 passed; the suite without the host-adapter files 535
passed, 1 skipped (those host files fail as before, with and without the patch).

## 0008

Found on 2026-12-28 while pushing the hardwared fix to `adurham/sunnypilot` `dev` from the prebuilt `push-wt`
clone: `git push adurham <sha>:refs/heads/dev` (with `2>&1 | tail -3 | cut -c1-160`) showed Adam a "Foreman could
not inspect `git push` ... `git diff` timed out" approval card, and his "go" only went through after an approval.
That clone's `dev` and `main` have unrelated histories (every prebuilt commit is a fresh tree; `dev` is
force-updated), so `repo.base_ref(head)` returned no merge-base at all and `detector.scan_range(repo, None, head)`
read the WHOLE history against the empty tree: `git diff -M` 74 MB / 3,932 paths (against 928 bytes for the correct
`f66421e975..e2dea0e09`), `git log -p --cc` over 96 prebuilt commits; on this box that is 18 s+ under load and it
also hit a missing alternate object (`fatal: unable to read 22283c75...`). The multi-branch path added by 0004
already resolved each branch plan's `refs/remotes/<remote>/<dst>` tip; the single-branch path only asked
`head@{upstream}`, which a sha has none of and a branch without an upstream config has none of either.

- `_push_report`: a single branch plan now resolves the destination's remote-tracking tip
  (`refs/remotes/<remote>/<dst>`) and, when it is an ancestor of what goes, reads `tip..head` via
  `_published_push_report` (a tip equal to the head publishes nothing and returns no report). Used only when the
  destination is certain (`_destination_certain`): an explicit `src:dst`, or one plain branch name with
  `push.default` simple/current and no `remote.<name>.push` / `.mirror` in config or `-c`.
- `_already_on_remote`: fallback base when `base_ref` yields none — the newest remote-tracking branch of that
  remote already contained in the head (every commit under it is already on the remote), so a new branch
  (`git push origin <sha>:refs/heads/rollback/...`) at an existing commit or above it is read for what it adds.
  Used by both the single- and multi-branch paths; no such branch leaves the whole-history read as before.

Measured on the real `push-wt` clone (copy at the failing state, `refs/remotes/adurham/dev` = `f66421e975`):
the exact screenshot command went from 18 s → approval card to 0.24 s → `None` (clean); the rollback-ref push
that took 95.9 s went to 0.40 s → `None`; `32b24b4efe:dev` 0.25 s → `None`.

Tests: `tests/0008-single-branch-push-reads-its-remote-tip-tests.patch` applies on top of the 0004-0007 test
patches; it adds `PushToTheChannelTheRemoteTracks` to `tests/test_gate.py` (4 tests: an orphan prebuilt channel
with a skip marker already on the remote, pushed clean by sha and by branch name passes; a dropped test blocks as
`test-deleted`; a new branch at a commit the remote already has passes; a new branch with a clean commit passes
and with a dropped test blocks). All 4 fail on the commit before this one (old code blocked the clean push on the
already-published skip and returned clean for the dropped test). With the series applied: `test_gate`,
`test_many_branches`, `test_detector` 242 passed; `test_pipeline`, `test_sarif_gate`, `test_sarif` 114 passed.

## 0007

**Not applied to the installed plugin (2026-12-21).** It loosens a guard that constrains the agent, so it goes live only
after Adam's go. `apply.sh` applies the whole series: from this commit on, any run of it, for whatever reason,
activates 0007 too.

A line finding is marked (it waits for a person) only when `foreman:allow` sits on the added line itself. In a patch
file that changes the patch, and a context line that carries it no longer applies. The commit-message line
`foreman:allow <path>: <reason>` covered deleted, moved and check files only. So a commit that added four reviewed
patches of the sunnypilot fork was refused for 14 skip markers in their text (upstream's own lines the patch passes by,
marks one patch adds and a later one removes, one inherited test skipped in two test-only modes), and there was no id
to allow.

`detector.detect` now marks a finding when its rule is `test-skipped`, its path ends in `.patch` or `.diff`, and that
exact path is named by such a line. Marked is all it is: the commit and the push stay blocked until a person runs
`/foreman allow <id>`. Unchanged: every other rule (a secret in a patch still blocks) and every other kind of file (a
line that can carry the marker still needs it).

Measured on the saved diff of that commit, in a scratch repository with a throwaway grants store: 14 plain blockers and
nothing to allow without 0007; with it 14 marked findings under 9 ids, blocked until the ninth is allowed.

What a grant covers is as before: that line of that file above that next line, for 24 hours. The patch's content as a
whole is not in the id, so equal lines in one patch share it (six of the 14 do).

Not changed, and worth knowing:

- `allowed_paths_in` accepts a line with no reason when more text follows it (its `\s+` crosses the newline). That was
  so for deleted, moved and check files before.
- `upstream_sync/foreman_scan.py` has no person to ask and counts a marked finding as passed, as it already did for the
  file rules.

Tests: `tests/0007-patch-file-skips-marked-by-message-tests.patch` applies on top of the 0004-0006 test patches. It adds
`SkipsInPatchFiles` to `tests/test_detector.py` (7 tests) and one to `tests/test_gate.py` (blocked, listed, allowed,
pushed under the same grant, blocked again for another skip in the same patch). 14 mutants of the change each fail at
least one of them. With the series applied: `test_detector`, `test_gate`, `test_many_branches` and `test_sarif_gate` 261
passed (253 before); the full suite fails the same 38 tests with and without 0007 (host adapters and four of the
board's, in a clean environment on this workstation).

## 0006

`gate.tokenize` treated `2>&1` as the word `2` followed by the redirection `>&1`, so a command like
`git push origin main merge/v1.0.4 2>&1` reached `_refs_published` with `2` as an extra refspec. The
gate then reported that the push publishes `2`, which Foreman cannot resolve to a commit, and asked a
person to approve an uninspected push even though both branches were already read cleanly. The
tokenizer now absorbs unquoted, non-escaped digits written directly against `<` or `>` as the
redirection's file descriptor (so no word is emitted); quoted or escaped digits remain words.

Tests: `tests/0006-fd-redirection-is-not-a-refspec-tests.patch` adds one case to `tests/test_many_branches.py`
(`git push origin main clean 2>&1` and `2>/dev/null` stay clean; a rigged branch with `2>&1` still blocks).
With the series applied: `tests/test_gate.py` + `tests/test_many_branches.py` 148 passed.

## 0005

`_multi_ref_report` reads each branch of a multi-ref push; a branch that contains its remote-tracking
tip uses `_published_push_report` (which already computes the verified upstream release exclusion), but
a branch with no remote tip fell through to a bare `detector.scan_range(repo, base, head, ...)` with no
`exclude`. That path is the fork's usual push of a not-yet-pushed branch that merged an upstream
release, so `git push origin main merge/v1.0.4` blocked on 15 findings in v1.0.4's own files
(`test-skipped`, `secret`, `test-deleted`, `check-changed`) even though the release tag verified.
The else branch now calls `_verified_upstream_release_commits(repo, head, shared)` and passes
`exclude=tuple(exclude)` (plus `_release_exclusion_note(tags)`), mirroring the single-branch path.

Tests: `tests/0005-multi-ref-release-exclusion-tests.patch` applies to a foreman checkout at the pin
on top of the 0004 test patch; it adds one case to `tests/test_many_branches.py` — a merged release
carrying a skip marker blocks a two-branch push without the exclusion and passes with it. With the
series applied: `tests/test_gate.py` + `tests/test_many_branches.py` 147 passed.

## 0004

The gate used to note "`git push` publishes more than one branch; Foreman inspects only the current
one" and ask a person for `--all`, `--branches`, any push of two refspecs, a wildcard refspec
(`refs/heads/*:refs/heads/*`), `:`/`push.default=matching`, and a `remote.<name>.push` with more than
one branch (the note the screenshot of 2026-12-14 hit). Now the refspecs are expanded to the
branches they name, and each branch is read as a push of its own:

- against the remote's tip for that branch (`refs/remotes/<remote>/<dst>`) when the branch contains
  it — a tip the branch does not contain is not what this push publishes (git refuses it, or it is
  forced and read from the base branch, as a single push already was); reading `tip..head` there was
  the read that spent 18 s on a rebased fork branch;
- else from where the branch leaves the base branch (`Repo.base_ref`);
- a branch whose tip is the commit being pushed publishes nothing and is skipped;
- a tag beside a branch is read for the history it publishes, and a finding says which branch or tag
  to fix (`(branch rigged)`), merged across branches by fingerprint.

A rig on any one of them blocks the push; a clean push of many needs no person. Still a person's:
a mirror (`--mirror`, `remote.<name>.mirror`), a group of remotes, a refspec that cannot be resolved
to a commit (git fails on it), and a set too large to read inside the budget — the scan stops 4 s
before the deadline and asks for the branches it did not reach, never for a pass. The pinned
upstream is asked once per push (`shared`), not once per branch: `_verified_upstream_release_commits`
would otherwise spend up to its 6 s `ls-remote` budget per branch.

Measured on the fork (`~/repos/hermes-agent`, 78 local branches): `git push --dry-run --all origin`
9.3 s, 0 findings (an approval before, nothing read); `git push --dry-run origin main fork/date-tail`
0.2 s (18 s before the tip rule); three named branches 0.2 s.

Tests: `tests/0004-push-of-several-branches-tests.patch` applies to a foreman checkout at the pin
(`cd <checkout> && patch -p1 < .../tests/0004-push-of-several-branches-tests.patch`) before
`python3 -m pytest tests`. It updates the pin's tests that asserted the old "a person approves every
multi-ref push" contract (six in `test_gate.py`) and adds `tests/test_many_branches.py` (13 tests:
`--all`, `--branches`, a wildcard, `remote.<name>.push` from config and `-c`, matching, a tag beside
a branch, an unresolvable ref, a mirror, the branch named per finding, a full-ref destination, a
deletion beside a branch, and the unchanged single-branch push). With the series applied: 146 pass
in those two files; the
full suite is 898 passed and 10 failed, all pre-existing — the 8 host-adapter failures of the pin
and 2 from 0003's rewording of the working-directory message (`adapters/foreman_hosts/core.py`'s
`_PLAIN` entry still names the pin's wording; the adapters are not part of the plugin install).

## 0003

Measured on the staged v1.0.3 merge (4,951 changed files):

- **`detector._makefile_changes`** read both sides of every changed file, and probed every folder
  for a Makefile with `git show`, before knowing whether any Makefile was there:
  `_check_findings` alone made 15,071 `git` calls in 43.3 s. It now lists the base once
  (`git ls-tree -r -t`) and reads a file only when it is a Makefile or a Makefile around it exists:
  14 calls, 0.09 s, the same finding. A check-file read that ends past the deadline now raises
  instead of reading as "no such file" (the old code answered 4 of 8 findings, no error, when the
  budget ran out mid-read).
- **`gate._merge_conclusion`** read the whole commit against HEAD before looking for a merge. That
  read spent the budget, the `rev-list <theirs> --not --remotes` check timed out inside `try_git`,
  the merge was taken for none, and the gate blocked on 164 findings in the release's own files
  (80 `test-skipped`, 7 `secret`, 77 `test-deleted`) with no error. The merge is now looked at
  first (a timeout there is raised), and the read against HEAD leaves out each file only the other
  side changed that the commit records exactly as the other side has it: the existing two-sided rule
  dropped every finding in such a file anyway, so the verdict is unchanged — the unpatched code,
  given unlimited time, also ends at 0 findings on v1.0.3 (after 56 s), and both give identical
  findings on a synthetic merge with resolution edits, deletions, renames and Makefile includes.
- **`detector.scan_range`** with a verified release (`exclude`) left only the per-commit scan out;
  the final diff still read every file the release brought and blocked on 165 findings (the 164
  plus the release's deletion of `website/package.json`, as `check-changed`). The final diff and
  the default checks now skip each path the release changed since it parted from the push's base
  **and** that the pushed commit keeps exactly as the release published it
  (`_published_unchanged`; gone on both sides counts). Still
  read in full: a file the resolution or the fork changed on top of the release, a fork-only file (a
  fork test the merge deletes stays `test-deleted`), a file the merge turned back to the common past
  (a fork's un-skip undone stays `test-skipped`), a rename unless both of its sides qualify, the
  history of every commit outside the release, the commit messages and the configured check. The
  same exclusion now also covers a push of a branch that follows the base branch
  (`_follows_the_base_report`), which 0002 had left out.

Result, `gate_command` on the v1.0.3 merge with the series applied to a copy of the installed
plugin: `git commit` (also `-F`, `-a`) about 5 s, 0 blockers; `git push origin HEAD:main` (also
`<branch>:main`, `--dry-run`, bare) about 7.5 s, 0 blockers — against 18.0 s and 164 blockers before.
Foreman's own suite at the pin (`test_detector`, `test_gate`, `test_sarif_gate`, `test_sarif`,
`test_pipeline`, `test_board`, `test_review`: 431 tests) fails the same two `test_board.Use` tests
with and without the series.

## Still not true

- A push that publishes a ref Foreman cannot resolve, a mirror, and a group of remotes still ask a
  person; the branch scan of a `--all` big enough to outlast the budget stops 4 s early and asks for
  the branches it did not reach (they are named) — that part is never read, and the approval covers
  it.
- The push exclusion needs `git ls-remote` of the pinned upstream. Offline nothing is excluded: the
  v1.0.3 push then blocks on 167 findings of the release's own (about 15 s, close to the budget, so a
  loaded machine may report "could not inspect" instead). Push it once the network is back.
- An upstream marker inside a file the fork also changed still blocks the push: the push reads such a
  file whole, and only the commit gate applies the two-sided rule. None in v1.0.3.
- Applying changes nothing in a running process: the gateway and `hermes-desktop-serve` keep the old
  module until they restart.

A patch stops applying when the catalog pin moves; at that point re-check the upstream file and
either rebase the patch or drop it if the fix landed upstream.
