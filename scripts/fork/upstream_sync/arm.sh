#!/usr/bin/env bash
# Arm automatic landing for the pinned upstream-sync driver. ARMED holds sha256(MANIFEST.sha256);
# any redeploy changes the manifest and invalidates this file.
set -euo pipefail
dst="${UPSTREAM_SYNC_DEPLOY_DIR:-$HOME/.hermes/scripts/upstream_sync}"
test -f "$dst/MANIFEST.sha256" || { echo "missing $dst/MANIFEST.sha256" >&2; exit 1; }
sha256sum "$dst/MANIFEST.sha256" | awk '{print $1}' > "$dst/ARMED"
chmod 600 "$dst/ARMED"
echo "ARMED $(cat "$dst/ARMED")"
