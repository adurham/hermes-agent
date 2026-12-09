#!/usr/bin/env bash
# Apply the local overlay patches to the installed foreman plugin.
#
# Foreman is a catalog plugin, not a git checkout: its code lives only in ~/.hermes/plugins/foreman,
# so an edit made there is invisible to the repo and lost on reinstall. The overlays are kept here
# (patch vs the catalog pin, foreman 0.2.1 @163097dbc00) and re-applied by this script.
#
#   scripts/fork/foreman_overlay/apply.sh            # apply, skipping patches already in place
#   scripts/fork/foreman_overlay/apply.sh --dry-run  # test each patch, change nothing
set -uo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
PLUGIN=${FOREMAN_PLUGIN:-$HOME/.hermes/plugins/foreman}
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

[ -d "$PLUGIN" ] || { echo "no foreman plugin at $PLUGIN"; exit 1; }

rc=0
for patch in "$DIR"/*.patch; do
  [ -f "$patch" ] || continue
  name=$(basename "$patch")
  if patch -p1 --dry-run -s -f -d "$PLUGIN" <"$patch" >/dev/null 2>&1; then
    if [ "$DRY" = 1 ]; then echo "would apply: $name"; else
      patch -p1 -s -f -d "$PLUGIN" <"$patch" && echo "applied: $name" || { echo "FAILED: $name"; rc=1; }
    fi
  elif patch -p1 -R --dry-run -s -f -d "$PLUGIN" <"$patch" >/dev/null 2>&1; then
    echo "already applied: $name"
  else
    echo "does not apply (plugin version changed?): $name"; rc=1
  fi
done
exit $rc
