#!/usr/bin/env bash
# Out-of-band watchdog for the upstream-release sync. Runs from a systemd user timer (not
# Hermes cron), uses bash/git/jq/curl only, and delivers alerts directly to Discord with its
# own credential file (~/.config/upstream-sync/discord.env, mode 0600) so a dead Hermes
# gateway or scheduler cannot silence it.
set -uo pipefail

state_dir="${UPSTREAM_SYNC_STATE_DIR:-$HOME/.hermes/cache/upstream_sync}"
deploy_dir="${UPSTREAM_SYNC_DEPLOY_DIR:-$HOME/.hermes/scripts/upstream_sync}"
repo="${UPSTREAM_SYNC_REPO:-$HOME/repos/hermes-agent-upstream-sync}"
cred="${UPSTREAM_SYNC_DISCORD_ENV:-$HOME/.config/upstream-sync/discord.env}"
wstate="$state_dir/watchdog.json"
wlog="$state_dir/watchdog.log"
state=""
if [ -f "$state_dir/state.json" ]; then state="$state_dir/state.json"; fi
state_file="$state_dir/state.json"
deadman_url="${UPSTREAM_SYNC_DEADMAN_URL:-git@github.com:adurham/hermes-deadman.git}"
deadman_key="${UPSTREAM_SYNC_DEADMAN_KEY:-$HOME/.ssh/hermes_deadman_deploy}"
deadman_runs="${UPSTREAM_SYNC_DEADMAN_RUNS_URL:-https://api.github.com/repos/adurham/hermes-deadman/actions/workflows/deadman.yml/runs?per_page=1}"
state="$state_file"


mkdir -p "$state_dir"
[ -f "$wstate" ] || printf '{"alerts":{}}\n' > "$wstate"
log() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$wlog"; }

send() {
  if [ ! -r "$cred" ]; then
    log "alert (no discord cred): $1"
    return 1
  fi
  # shellcheck disable=SC1090
  . "$cred"
  if [ -z "${DISCORD_BOT_TOKEN:-}" ] || [ -z "${DISCORD_HOME_CHANNEL:-}" ]; then
    log "alert (empty discord cred): $1"
    return 1
  fi
  local payload
  payload=$(jq -n --arg c "$1" '{content:$c}')
  curl -fsS --max-time 20 -H "Authorization: Bot ${DISCORD_BOT_TOKEN}" \
    -H 'Content-Type: application/json' -d "$payload" \
    "https://discord.com/api/v10/channels/${DISCORD_HOME_CHANNEL}/messages" >/dev/null 2>&1
}

alert() {
  local key="$1" msg="$2" prev now
  prev=$(jq -r --arg k "$key" '.alerts[$k] // 0' "$wstate" 2>/dev/null || echo 0)
  now=$(date +%s)
  if (( now - prev >= 86400 )); then
    jq --arg k "$key" --argjson t "$now" '.alerts[$k] = $t' "$wstate" > "$wstate.tmp" && mv "$wstate.tmp" "$wstate"
    send "$msg" || log "send failed for $key"
    log "ALERT $key: $msg"
  fi
}

push_heartbeat() {
  local ts tmp payload rc
  ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  tmp=$(mktemp -d "${TMPDIR:-/tmp}/upsync-hb.XXXXXX") || return 1
  if [ -f "$state_file" ] && jq -e . "$state_file" >/dev/null 2>&1; then
    jq -n --arg u "$ts" --slurpfile s "$state_file" '{updated_at:$u, watchdog_at:(now|floor), state:($s[0] // {})}' > "$tmp/heartbeat.json"
  else
    jq -n --arg u "$ts" '{updated_at:$u, watchdog_at:(now|floor), state:{}}' > "$tmp/heartbeat.json"
  fi
  (
    cd "$tmp" || exit 1
    git init -q --initial-branch heartbeat || exit 1
    git add heartbeat.json || exit 1
    git -c user.name='Hermes Upstream Sync' -c user.email='amdnative@gmail.com' -c commit.gpgsign=false \
      -c core.hooksPath=/dev/null commit -q -m "upstream-sync heartbeat $ts" || exit 1
    GIT_SSH_COMMAND="ssh -F /dev/null -i ${deadman_key} -o IdentitiesOnly=yes -o IdentityAgent=none -o BatchMode=yes -o UserKnownHostsFile=${HOME}/.ssh/known_hosts -o StrictHostKeyChecking=yes" \
      GIT_TERMINAL_PROMPT=0 timeout 60 git -c core.hooksPath=/dev/null push --force --no-verify \
      "$deadman_url" HEAD:refs/heads/heartbeat >/dev/null 2>&1
  )
  rc=$?
  rm -rf "$tmp"
  return "$rc"
}

check_deadman_workflow() {
  local runs created status conclusion age
  runs=$(curl -fsS --max-time 20 -H 'User-Agent: hermes-upstream-watchdog' "$deadman_runs" 2>/dev/null) || {
    alert deadman_api "upstream-sync WATCHDOG: could not query the GitHub deadman workflow status"
    return
  }
  created=$(printf '%s' "$runs" | jq -r '.workflow_runs[0].created_at // empty' 2>/dev/null)
  if [ -z "$created" ]; then
    alert deadman_missing "upstream-sync WATCHDOG: GitHub deadman workflow has no runs yet"
    return
  fi
  age=$(age_hours "$created")
  if [ "$age" -ge 3 ]; then
    alert deadman_workflow "upstream-sync WATCHDOG: GitHub deadman workflow last ran ${created} (>=3h ago)"
  fi
  status=$(printf '%s' "$runs" | jq -r '.workflow_runs[0].status // empty' 2>/dev/null)
  conclusion=$(printf '%s' "$runs" | jq -r '.workflow_runs[0].conclusion // empty' 2>/dev/null)
  if [ "$status" = "completed" ] && [ -n "$conclusion" ] && [ "$conclusion" != "success" ]; then
    alert deadman_failed "upstream-sync WATCHDOG: GitHub deadman workflow last conclusion was ${conclusion}"
  fi
}

age_hours() {
  local iso="$1" ts now
  ts=$(date -u -d "$iso" +%s 2>/dev/null) || { echo 999999; return; }
  now=$(date +%s)
  echo $(( (now - ts) / 3600 ))
}

check_disk() {
  local threshold="${UPSTREAM_SYNC_DISK_WARN_PCT:-75}" pct free
  pct=$(df -P / 2>/dev/null | awk 'NR==2 {gsub(/%/,"",$5); print $5}') || return 0
  case "$pct" in ''|*[!0-9]*) return 0 ;; esac
  free=$(df -h / 2>/dev/null | awk 'NR==2 {print $4}') || free="?"
  if [ "$pct" -gt "$threshold" ]; then
    alert "disk-root-over-${threshold}" "upstream-sync WATCHDOG: root filesystem / is ${pct}% used (${free} free) — over the ${threshold}% threshold"
  fi
  if [ "$pct" -gt 90 ]; then
    alert "disk-root-critical-90" "upstream-sync WATCHDOG: root filesystem / is ${pct}% used (${free} free) — critical (>90%)"
  fi
}

# 1. Manifest integrity.
if ! ( cd "$deploy_dir" 2>/dev/null && sha256sum -c --quiet MANIFEST.sha256 >/dev/null 2>&1 ); then
  rm -f "$deploy_dir/ARMED"
  alert manifest "upstream-sync WATCHDOG: MANIFEST.sha256 check failed in ${deploy_dir} — DISARMED"
fi

# 2. ARMED latch present and matching the manifest hash.
if [ ! -f "$deploy_dir/ARMED" ] || [ ! -f "$deploy_dir/MANIFEST.sha256" ]; then
  alert armed "upstream-sync WATCHDOG: land mode is NOT ARMED (ARMED missing or manifest missing)"
else
  want=$(sha256sum "$deploy_dir/MANIFEST.sha256" | awk '{print $1}')
  got=$(tr -d '[:space:]' < "$deploy_dir/ARMED")
  if [ "$want" != "$got" ]; then
    alert armed "upstream-sync WATCHDOG: ARMED does not match MANIFEST.sha256 — land mode is disarmed"
  fi
fi

# 3. State freshness / unresolved items.
if [ ! -f "$state" ]; then
  alert state "upstream-sync WATCHDOG: state.json missing at ${state}"
else
  last_run=$(jq -r '.last_run // empty' "$state")
  last_ok=$(jq -r '.last_success // empty' "$state")
  if [ -z "$last_run" ] || [ "$(age_hours "$last_run")" -ge 13 ]; then
    alert last_run "upstream-sync WATCHDOG: no run since ${last_run:-never} (>=13h)"
  fi
  if [ -z "$last_ok" ] || [ "$(age_hours "$last_ok")" -ge 26 ]; then
    alert last_success "upstream-sync WATCHDOG: no successful run since ${last_ok:-never} (>=26h)"
  fi
  # A later successful land supersedes an earlier error (ISO-8601 UTC strings sort lexically).
  err_at=$(jq -r 'if (.last_error.at // "") > (.last_land.at // "") then .last_error.at else empty end' "$state")
  if [ -n "$err_at" ] && [ "$(age_hours "$err_at")" -ge 24 ]; then
    alert last_error "upstream-sync WATCHDOG: last error $(jq -r '.last_error.kind // "?"' "$state") unresolved since ${err_at}"
  fi
  while IFS=$'\t' read -r tag updated; do
    [ -n "$tag" ] || continue
    if [ "$(age_hours "$updated")" -ge 24 ]; then
      alert "handoff:$tag" "upstream-sync WATCHDOG: ${tag} still needs a hand merge since ${updated}"
    fi
  done < <(jq -r '.tags // {} | to_entries[] | select(.value.status == "handoff") | [.key, (.value.updated // "")] | @tsv' "$state" 2>/dev/null)

  # 4. origin main ancestry vs last recorded tip, and signed tip.
  tip=$(jq -r '.last_origin_tip // empty' "$state")
  if [ -d "$repo/.git" ]; then
    if GIT_TERMINAL_PROMPT=0 timeout 60 git -C "$repo" -c core.hooksPath=/dev/null fetch -q --no-tags origin main 2>>"$wlog"; then
      origin_sha=$(GIT_TERMINAL_PROMPT=0 git -C "$repo" -c core.hooksPath=/dev/null rev-parse origin/main 2>/dev/null)
      if [ -n "$tip" ] && [ -n "$origin_sha" ]; then
        if ! git -C "$repo" -c core.hooksPath=/dev/null merge-base --is-ancestor "$tip" "$origin_sha" 2>/dev/null; then
          alert rewritten "upstream-sync WATCHDOG: origin/main no longer descends from last recorded tip ${tip:0:12} (now ${origin_sha:0:12})"
        fi
      fi
      if [ -n "$origin_sha" ]; then
        if ! git -C "$repo" cat-file commit "$origin_sha" 2>/dev/null | grep -q '^gpgsig '; then
          rm -f "$deploy_dir/ARMED"
          alert unsigned "upstream-sync WATCHDOG: origin/main tip ${origin_sha:0:12} is not signed — DISARMED"
        fi
      fi

      # 5. Weekly alive line.
      now=$(date +%s)
      last_alive=$(jq -r '.last_alive // 0' "$wstate" 2>/dev/null || echo 0)
      if (( now - last_alive >= 604800 )); then
        latest_tag=$(jq -r '.tags // {} | keys | sort | last // "none"' "$state" 2>/dev/null)
        if send "upstream-sync alive: fork main ${origin_sha:0:12}, tracked release ${latest_tag}, last run ${last_run:-never}, armed=$( [ -f "$deploy_dir/ARMED" ] && echo yes || echo no )"; then
          jq --argjson t "$now" '.last_alive = $t' "$wstate" > "$wstate.tmp" && mv "$wstate.tmp" "$wstate"
        fi
      fi
    else
      alert fetch "upstream-sync WATCHDOG: could not fetch origin main from ${repo}"
    fi
  fi
fi

# 6. External dead-man heartbeat: push state+timestamp to the public deadman repo and confirm
#    the GitHub Actions checker is running recently.
if push_heartbeat; then
  log "deadman heartbeat pushed"
else
  alert deadman_push "upstream-sync WATCHDOG: could not push the deadman heartbeat to GitHub"
fi
# GitHub Actions schedule never fired for the new deadman repo; the external check now runs from
# pve01's cron (/root/d.py) reading the heartbeat branch, so do not alert on GitHub's last run.
check_disk
exit 0
