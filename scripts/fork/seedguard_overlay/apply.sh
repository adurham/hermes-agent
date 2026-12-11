#!/usr/bin/env bash
# Apply the local overlay patches to the installed seedguard plugin.
#
# Seedguard is a catalog plugin (Investorquab/Seedguard), not a git checkout of this repo: its code lives
# only in ~/.hermes/plugins/seedguard, so an edit made there is invisible to the repo and lost on reinstall.
# The overlays are kept here (patches against the catalog pin 889dcb0, seedguard v0.1.2) and re-applied by
# this script. Patches are applied in file order; each is skipped if it is already in place.
#
#   scripts/fork/seedguard_overlay/apply.sh            # apply, skipping patches already in place
#   scripts/fork/seedguard_overlay/apply.sh --dry-run  # test each patch, change nothing
set -uo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
PLUGIN=${SEEDGUARD_PLUGIN:-$HOME/.hermes/plugins/seedguard}
PIN=889dcb03308571a7a39af050bfacf7518d2d6fce
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

[ -d "$PLUGIN" ] || { echo "no seedguard plugin at $PLUGIN"; exit 1; }

head=$(git -C "$PLUGIN" rev-parse HEAD 2>/dev/null || echo unknown)
[ "$head" = "$PIN" ] || echo "note: plugin HEAD is ${head:0:7}, patches were cut against ${PIN:0:7}"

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
