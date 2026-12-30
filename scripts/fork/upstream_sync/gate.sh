#!/usr/bin/env bash
# Fork gate for the upstream-release sync: run inside the staging checkout after the merge
# commit is made and before anything is pushed. Exit 0 only when every step is green.
#
# The gate is pinned:
#   * gate.sh, foreman_scan.py and foreman_plugin are the deployed copies (not the merged tree);
#   * contract gate and pre_push run from a hybrid "judge" commit built from the pre-merge base
#     tree for scripts/, tests/, configs and CI, with the merged source layered on top, never
#     from the merged tree's own checks/tests.
# Env (set by the driver): UPSTREAM_SYNC_GATE_BASE (pre-merge origin/<branch> sha),
# UPSTREAM_SYNC_GATE_BRANCH (branch, default main), UPSTREAM_SYNC_GATE_TAG.
set -uo pipefail

base="${UPSTREAM_SYNC_GATE_BASE:-origin/${UPSTREAM_SYNC_GATE_BRANCH:-main}}"
tag="${UPSTREAM_SYNC_GATE_TAG:-}"
repo="$(pwd)"
gate_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
merged="$(git -C "$repo" rev-parse HEAD)"
fail=0

# The driver provisions a merged test environment when the release changes dependency inputs and
# passes its interpreter here; with it the gate never asks the no-network sandbox to sync the
# checkout's base environment (which the merged pyproject/uv.lock would force it to). Without it
# (an unchanged dependency set, a custom --gate-cmd) the checkout's own activated env is used.
gate_python() {
  if [ -n "${UPSTREAM_SYNC_TEST_PYTHON:-}" ] && [ -x "${UPSTREAM_SYNC_TEST_PYTHON}" ]; then
    env -u __HERMES_ACTIVATED HERMES_PYTHON="$UPSTREAM_SYNC_TEST_PYTHON" \
      __HERMES_TEST_PYTHON="$UPSTREAM_SYNC_TEST_PYTHON" "$UPSTREAM_SYNC_TEST_PYTHON" "$@"
  else
    scripts/hermes-python "$@"
  fi
}

scan="$gate_dir/foreman_scan.py"
[ -f "$scan" ] || scan="scripts/fork/upstream_sync/foreman_scan.py"
if [ -d "$gate_dir/foreman_plugin/foreman" ]; then
  foreman_py="$gate_dir/foreman_plugin"
elif [ -n "${UPSTREAM_SYNC_FOREMAN_PLUGIN:-}" ]; then
  foreman_py="$UPSTREAM_SYNC_FOREMAN_PLUGIN"
else
  foreman_py="${HOME}/.hermes/plugins/foreman"
fi
run_foreman() { PYTHONPATH="${foreman_py}${PYTHONPATH:+:$PYTHONPATH}" /usr/bin/python3 "$scan" "$@"; }

# 1. Foreman content scan on the real merged HEAD, before any judge checkout.
echo "gate: foreman content scan over fork-authored changes"
if [ -n "$tag" ]; then
  run_foreman --repo . --base "$base" --head HEAD --upstream-tag "refs/tags/${tag}" || fail=1
else
  run_foreman --repo . --base "$base" --head HEAD || fail=1
fi

# 2. Build the pinned judge commit: base tree for judge paths, merged tree for everything else.
orig_ref="$(git -C "$repo" rev-parse --abbrev-ref HEAD)"
tmp="$(mktemp -d "${TMPDIR:-/tmp}/upstream-sync-judge.XXXXXX")"
wt="$tmp/wt"
cleanup() {
  git -C "$repo" -c core.hooksPath=/dev/null worktree remove --force "$wt" >/dev/null 2>&1 || true
  rm -rf "$tmp" >/dev/null 2>&1 || true
  if [ -n "$orig_ref" ] && [ "$orig_ref" != "HEAD" ]; then
    git -C "$repo" -c core.hooksPath=/dev/null checkout -q -f "$orig_ref" >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

judge_ok=1
git -C "$repo" -c core.hooksPath=/dev/null worktree add -q --detach "$wt" "$base" || judge_ok=0
if [ "$judge_ok" = 1 ]; then
  judge_paths=(
    -- . ':(exclude)scripts' ':(exclude)tests' ':(exclude)hermes_cli/update_contract_gate.py'
    ':(exclude)ruff.toml' ':(exclude)pyproject.toml' ':(exclude)uv.lock' ':(exclude)setup-hermes.sh'
    ':(exclude)activate' ':(exclude)activate.fish' ':(exclude)lefthook.yml' ':(exclude).github'
  )
  # Existing/changed non-judge files come from the merged tree; deletions are applied there.
  # --no-renames: a rename reported as R drops the old path from --name-only's output, so the
  # deletion pass below never removed it and the judge kept the pre-merge file at the old path
  # (a release that renames a module leaves it behind, and base's guards then flag its old imports).
  git -C "$repo" diff --no-renames --name-only -z --diff-filter=ACMRT "$base" "$merged" "${judge_paths[@]}" \
    | xargs -0 -r -n 200 git -C "$wt" checkout -q "$merged" -- || judge_ok=0
  git -C "$repo" diff --no-renames --name-only -z --diff-filter=D "$base" "$merged" "${judge_paths[@]}" \
    | xargs -0 -r -n 200 git -C "$wt" rm -f -q --ignore-unmatch -- || judge_ok=0
  git -C "$wt" add -A >/dev/null 2>&1 || judge_ok=0
  git -C "$wt" -c core.hooksPath=/dev/null -c user.name="Gate Judge" -c user.email="gate@example.invalid" \
    -c commit.gpgsign=false commit -q -m "gate judge: merged source with pinned base judge paths" || judge_ok=0
  judge_sha="$(git -C "$wt" rev-parse HEAD 2>/dev/null || true)"
fi
if [ "$judge_ok" != 1 ] || [ -z "${judge_sha:-}" ]; then
  echo "gate: FAILED — could not build the pinned judge tree"
  exit 1
fi

# 2b. Lockfile source pre-check on the merged commit (before any provisioning or judge checkout):
#     a lockfile must not point a dependency at a git/url/path/non-default-registry source that
#     neither the base nor the upstream tag already had.
locks="$gate_dir/lockfile_check.py"
[ -f "$locks" ] || locks="scripts/fork/upstream_sync/lockfile_check.py"
echo "gate: lockfile source pre-check (merged vs base and tag)"
/usr/bin/python3 "$locks" --repo . --base "$base" --head "$merged" ${tag:+--tag "$tag"} || fail=1

# 3. Run the pinned judge checks in the staging checkout at the judge commit (same repo path so
#    the checkout's dev environment stays valid; worktree restored by the trap).
echo "gate: checkout pinned judge tree ${judge_sha:0:12} (base ${base:0:12})"
git -C "$repo" -c core.hooksPath=/dev/null checkout -q -f --detach "$judge_sha" || {
  echo "gate: FAILED — judge checkout failed"
  exit 1
}

contract_gate() {
  gate_python -c 'from hermes_cli.update_contract_gate import run_contract_gate; ok, msg, tail = run_contract_gate("."); print(msg); print(tail[-4000:] if not ok else ""); raise SystemExit(0 if ok else 1)'
}
echo "gate: fork contract gate (pinned)"
if ! contract_gate; then
  # A release that changes an API changes its own tests in the same release; the pinned base tests then
  # fail against the new source. Retry once with upstream's copies of the test files the fork never
  # modified (contract_overlay.py); a failure that survives is a real one. Tests the fork modified or
  # added stay pinned to the base.
  overlay="$gate_dir/contract_overlay.py"
  [ -f "$overlay" ] || overlay="scripts/fork/upstream_sync/contract_overlay.py"
  echo "gate: pinned contract tests failed; retrying with upstream's updated tests for files the fork never modified"
  if overlay_out="$(/usr/bin/python3 "$overlay" --repo "$repo" --base "$base" --merged "$merged" --worktree "$wt")" \
     && git -C "$wt" add -A >/dev/null 2>&1 \
     && git -C "$wt" -c core.hooksPath=/dev/null -c user.name="Gate Judge" -c user.email="gate@example.invalid" \
          -c commit.gpgsign=false commit -q -m "gate judge: contract retry with upstream-updated tests" \
     && judge2_sha="$(git -C "$wt" rev-parse HEAD)" \
     && git -C "$repo" -c core.hooksPath=/dev/null checkout -q -f --detach "$judge2_sha"; then
    echo "$overlay_out"
    if contract_gate; then
      echo "gate-notice: contract gate passed only with upstream's updated tests ($(echo "$overlay_out" | head -1))"
    else
      fail=1
    fi
  else
    echo "$overlay_out"
    echo "gate: no upstream test updates to retry with; the pinned contract failure stands"
    fail=1
  fi
  git -C "$repo" -c core.hooksPath=/dev/null checkout -q -f --detach "$judge_sha" || {
    echo "gate: FAILED — judge checkout failed"
    exit 1
  }
fi

echo "gate: pre-push guards over ${base}..${judge_sha:0:12} (pinned)"
patient="$gate_dir/patient_pre_push.py"
[ -f "$patient" ] || patient="scripts/fork/upstream_sync/patient_pre_push.py"
gate_python "$patient" --repo . --base "$base" --head HEAD || fail=1

# 3b. Static check: an undefined name the merge itself creates (a fork-only line using a name the
#     release stopped importing merges cleanly and then dies at import, while the contract suite
#     stays green). Seconds; runs under the judge tree's pinned ruff.
statics="$gate_dir/static_checks.py"
[ -f "$statics" ] || statics="scripts/fork/upstream_sync/static_checks.py"
echo "gate: static checks (undefined names introduced by the merge)"
gate_python "$statics" --repo . --base "$base" --head "$merged" ${tag:+--tag "$tag"} || fail=1

# 4. Candidate guards: the release's own scripts/check*, pre_push.py and lefthook.yml become the
#    fork's guards once merged, so run the merged copies against the merged tree (only when the
#    release changed one). The judge above never executes them.
guards="$gate_dir/candidate_guards.sh"
[ -f "$guards" ] || guards="scripts/fork/upstream_sync/candidate_guards.sh"
echo "gate: candidate guards (merged guard scripts against the merged tree)"
if git -C "$repo" -c core.hooksPath=/dev/null checkout -q -f --detach "$merged"; then
  if [ -n "${UPSTREAM_SYNC_TEST_PYTHON:-}" ] && [ -x "${UPSTREAM_SYNC_TEST_PYTHON}" ]; then
    UPSTREAM_SYNC_GUARD_CMD="${UPSTREAM_SYNC_TEST_PYTHON} ${patient} --repo . --base ${base} --head HEAD" \
      bash "$guards" "$repo" "$base" "$merged" || fail=1
  else
    bash "$guards" "$repo" "$base" "$merged" || fail=1
  fi
else
  echo "gate: FAILED — could not check out the merged tree for the candidate guards"
  fail=1
fi

if [ "$fail" -ne 0 ]; then
  echo "gate: FAILED"
  exit 1
fi
echo "gate: OK"
