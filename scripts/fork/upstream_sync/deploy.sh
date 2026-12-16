#!/usr/bin/env bash
# Deploy the pinned upstream-sync driver from the fork into ~/.hermes/scripts/upstream_sync/.
# Run after changing anything under scripts/fork/upstream_sync/ on fork main.
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
src="$repo/scripts/fork/upstream_sync"
dst="${UPSTREAM_SYNC_DEPLOY_DIR:-$HOME/.hermes/scripts/upstream_sync}"

mkdir -p "$dst"
for f in sync_upstream_release.py gate.sh foreman_scan.py; do
  install -m 0755 "$src/$f" "$dst/$f"
done
/usr/bin/python3 -m py_compile "$dst/sync_upstream_release.py" "$dst/foreman_scan.py"
( cd "$src" && sha256sum sync_upstream_release.py gate.sh foreman_scan.py > "$dst/MANIFEST.sha256" )
echo "deployed to $dst:"
cat "$dst/MANIFEST.sha256"
