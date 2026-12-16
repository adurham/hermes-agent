#!/usr/bin/env bash
# Fork gate for the upstream-release sync: run inside the staging checkout after the merge
# commit is made and before anything is pushed. Exit 0 only when every step is green.
#
# Env (set by the driver): UPSTREAM_SYNC_GATE_BASE (pre-merge origin/<branch> sha),
# UPSTREAM_SYNC_GATE_BRANCH (branch, default main), UPSTREAM_SYNC_GATE_TAG.
set -uo pipefail

base="${UPSTREAM_SYNC_GATE_BASE:-origin/${UPSTREAM_SYNC_GATE_BRANCH:-main}}"
tag="${UPSTREAM_SYNC_GATE_TAG:-}"
fail=0

echo "gate: fork contract gate"
scripts/hermes-python -c 'from hermes_cli.update_contract_gate import run_contract_gate; ok, msg, _ = run_contract_gate("."); print(msg); raise SystemExit(0 if ok else 1)' || fail=1

echo "gate: pre-push guards over ${base}..HEAD"
scripts/hermes-python scripts/pre_push.py --base "$base" --head HEAD || fail=1

echo "gate: foreman content scan over fork-authored changes"
gate_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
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
if [ -n "$tag" ]; then
  run_foreman --repo . --base "$base" --head HEAD --upstream-tag "refs/tags/${tag}" || fail=1
else
  run_foreman --repo . --base "$base" --head HEAD || fail=1
fi

if [ "$fail" -ne 0 ]; then
  echo "gate: FAILED"
  exit 1
fi
echo "gate: OK"
