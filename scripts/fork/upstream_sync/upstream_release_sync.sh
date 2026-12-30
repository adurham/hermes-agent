#!/usr/bin/env bash
# Six-hourly upstream release sync: automatic landing when the pinned driver is ARMED
# (ARMED must match MANIFEST.sha256), otherwise the driver falls back to report-only.
# The driver lives in the fork (scripts/fork/upstream_sync/sync_upstream_release.py), is deployed
# to ~/.hermes/scripts/upstream_sync/ by scripts/fork/upstream_sync/deploy.sh, and stages in its
# own clone, never in the live checkout.
# No age soak: --min-age-hours 0 lands a release as soon as the full-suite regression check is
# clean; a regression holds the land (owner, 2026-12-29).
set -uo pipefail
state_dir="${UPSTREAM_SYNC_STATE_DIR:-$HOME/.hermes/cache/upstream_sync}"
mkdir -p "$state_dir"
# Own scope: a cron worker is capped at 4 GiB and the land gate's type check was OOM-killed there.
exec flock -n "$state_dir/wrapper.lock" timeout -k 60 9000 \
  systemd-run --user --scope --quiet --collect -p MemoryMax=24G \
  /usr/bin/python3 "$HOME/.hermes/scripts/upstream_sync/sync_upstream_release.py" --mode land --min-age-hours 0 "$@"
