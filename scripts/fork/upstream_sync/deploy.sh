#!/usr/bin/env bash
# Deploy the pinned upstream-sync driver from the fork into ~/.hermes/scripts/upstream_sync/.
# Run after changing anything under scripts/fork/upstream_sync/ on fork main. Any redeploy
# disarms land mode until scripts/fork/upstream_sync/arm.sh is run again.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
src="$repo/scripts/fork/upstream_sync"
dst="${UPSTREAM_SYNC_DEPLOY_DIR:-$HOME/.hermes/scripts/upstream_sync}"

mkdir -p "$dst"
for f in sync_upstream_release.py regress_check.py regress_suite.py gate.sh candidate_guards.sh patient_pre_push.py contract_overlay.py static_checks.py lockfile_check.py provision.py foreman_scan.py arm.sh; do
  install -m 0755 "$src/$f" "$dst/$f"
done
# The cron entry point sits one level above the pinned directory; ARMED still gates landing.
install -m 0755 "$src/upstream_release_sync.sh" "$(dirname "$dst")/upstream_release_sync.sh"
# Pin the Foreman detector beside the gate so the judge does not depend on ~/.hermes/plugins.
rm -rf "$dst/foreman_plugin"
mkdir -p "$dst/foreman_plugin"
cp -R "$HOME/.hermes/plugins/foreman/foreman" "$dst/foreman_plugin/foreman"
find "$dst/foreman_plugin" -name '__pycache__' -type d -prune -exec rm -rf {} +
/usr/bin/python3 -m py_compile "$dst/sync_upstream_release.py" "$dst/regress_check.py" "$dst/regress_suite.py" "$dst/static_checks.py" "$dst/contract_overlay.py" "$dst/lockfile_check.py" "$dst/provision.py" "$dst/foreman_scan.py"
(
  cd "$dst"
  {
    sha256sum sync_upstream_release.py regress_check.py regress_suite.py gate.sh candidate_guards.sh patient_pre_push.py contract_overlay.py static_checks.py lockfile_check.py provision.py foreman_scan.py arm.sh
    find foreman_plugin -type f -print0 | sort -z | xargs -0 sha256sum
  } > "$dst/MANIFEST.sha256"
)
rm -f "$dst/ARMED"
echo "deployed to $dst (DISARMED — re-arm with $dst/arm.sh after review):"
cat "$dst/MANIFEST.sha256"
