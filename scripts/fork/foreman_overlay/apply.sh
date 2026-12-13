#!/usr/bin/env bash
# Apply the local overlay patches to the installed foreman plugin.
#
# Foreman is a catalog plugin, not a git checkout: its code lives only in ~/.hermes/plugins/foreman,
# so an edit made there is invisible to the repo and lost on reinstall. The overlays are kept here
# (a series against the catalog pin, foreman 0.2.1 @163097dbc00, each patch made on top of the ones
# before it, applied in name order) and re-applied by this script.
#
#   scripts/fork/foreman_overlay/apply.sh            # apply, skipping patches already in place
#   scripts/fork/foreman_overlay/apply.sh --dry-run  # apply the series to a scratch copy, change nothing
set -uo pipefail
DIR=$(cd "$(dirname "$0")" && pwd)
PLUGIN=${FOREMAN_PLUGIN:-$HOME/.hermes/plugins/foreman}
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

[ -d "$PLUGIN" ] || { echo "no foreman plugin at $PLUGIN"; exit 1; }

PATCHES=()
for p in "$DIR"/*.patch; do [ -f "$p" ] && PATCHES+=("$p"); done
N=${#PATCHES[@]}
WORK=$(mktemp -d "${TMPDIR:-/tmp}/foreman-overlay.XXXXXX") || exit 1
trap 'rm -rf "$WORK"' EXIT

# -F0: a hunk applies exactly or not at all (fuzz could land it in the wrong place on another plugin
# version); no .orig backups are left in the plugin.
run_patch() {  # run_patch <dir> <patch file> [patch options...]
  local dir=$1 file=$2
  shift 2
  patch -p1 -F0 -s -f --no-backup-if-mismatch -d "$dir" "$@" <"$file"
}

fresh_copy() {  # fresh_copy <dir>: the plugin as it is now
  rm -rf "$1" && mkdir -p "$1" && cp -a "$PLUGIN/." "$1/"
}

# How much of the series is in place: the longest run 1..k that unwinds cleanly, last patch first. A
# later patch may rewrite lines an earlier one added, so asking each patch on its own whether it is
# applied would answer no for the earlier one once the later one is in.
k=$N
while [ "$k" -gt 0 ]; do
  fresh_copy "$WORK/probe" || exit 1
  i=$k
  while [ "$i" -gt 0 ] && run_patch "$WORK/probe" "${PATCHES[$((i - 1))]}" -R >/dev/null 2>&1; do
    i=$((i - 1))
  done
  [ "$i" -eq 0 ] && break
  k=$((k - 1))
done

# A dry run applies the rest of the series to a scratch copy: a patch may need the ones before it.
TARGET=$PLUGIN
if [ "$DRY" = 1 ]; then
  TARGET=$WORK/target
  fresh_copy "$TARGET" || exit 1
fi

rc=0
for ((i = 0; i < N; i++)); do
  patch_file=${PATCHES[$i]}
  name=$(basename "$patch_file")
  if [ "$i" -lt "$k" ]; then
    echo "already applied: $name"
  elif run_patch "$TARGET" "$patch_file" --dry-run >/dev/null 2>&1; then
    if run_patch "$TARGET" "$patch_file"; then
      if [ "$DRY" = 1 ]; then echo "would apply: $name"; else echo "applied: $name"; fi
    else
      echo "FAILED: $name"; rc=1
    fi
  elif run_patch "$TARGET" "$patch_file" -R --dry-run >/dev/null 2>&1; then
    echo "already applied: $name"
  else
    echo "does not apply (plugin version changed?): $name"; rc=1
  fi
done
exit $rc
