#!/usr/bin/env bash
# Candidate-guards stage of the upstream-sync gate (pinned; called by gate.sh, deployed beside it).
#
# gate.sh judges a merge with the BASE copies of scripts/, tests/ and the lint configs, so a merged
# guard script never runs there. After the merge lands, though, those merged copies ARE the fork's
# guards for every later commit, push and gate. When the release changed one, this stage checks the
# merged copies against the merged tree instead of holding the release for a human:
#   1. inventory: no guard that existed on the base is missing from the merged tree, and the
#      pre-push hook is still wired (lefthook.yml names scripts/pre_push.py);
#   2. forward compatibility: the merged pre_push.py (which runs the merged scripts/check guards)
#      exits 0 over base..merged.
#
# Usage: candidate_guards.sh <repo> <base-sha> <merged-sha>   (repo checked out at <merged-sha>)
# Env:   UPSTREAM_SYNC_GUARD_CMD overrides the forward-compatibility command (tests).
# Exit:  0 ok or nothing to check, 1 a guard check failed (reason printed).
set -uo pipefail

repo="${1:?repo}"; base="${2:?base}"; merged="${3:?merged}"
patient="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/patient_pre_push.py"
cd "$repo" || { echo "candidate-guards: FAILED: cannot enter $repo"; exit 1; }

guard_re='^(scripts/check[^/]*|scripts/pre_push\.py|lefthook\.yml)$'
touched=$(git diff --name-only "$base" "$merged" | grep -E "$guard_re" || true)
if [ -z "$touched" ]; then
  echo "candidate-guards: release did not change scripts/check*, scripts/pre_push.py or lefthook.yml — skipped"
  exit 0
fi
echo "candidate-guards: release changed: $(echo "$touched" | tr '\n' ' ')"

fail=0
inventory() { git ls-tree -r --name-only "$1" -- scripts lefthook.yml | grep -E "$guard_re" | sort; }
missing=$(comm -23 <(inventory "$base") <(inventory "$merged"))
if [ -n "$missing" ]; then
  echo "candidate-guards: FAILED: guard(s) present on the base are missing after the merge:"
  echo "$missing" | sed 's/^/  - /'
  fail=1
fi
if git cat-file -e "$base:lefthook.yml" 2>/dev/null; then
  if git show "$base:lefthook.yml" | grep -q 'pre_push'; then
    if ! git show "$merged:lefthook.yml" 2>/dev/null | grep -q 'pre_push'; then
      echo "candidate-guards: FAILED: lefthook.yml no longer wires scripts/pre_push.py"
      fail=1
    fi
  fi
fi

cmd="${UPSTREAM_SYNC_GUARD_CMD:-scripts/hermes-python $patient --repo . --base $base --head HEAD}"
echo "candidate-guards: running the merged guards: $cmd"
if ! bash -c "$cmd"; then
  echo "candidate-guards: FAILED: the merged guards reject the merged tree"
  fail=1
fi

if [ "$fail" -ne 0 ]; then
  exit 1
fi
echo "candidate-guards: OK"
