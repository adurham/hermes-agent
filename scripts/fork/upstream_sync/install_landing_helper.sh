#!/usr/bin/env bash
# Install the root-owned landing helper and move the bot keys to the upstream-sync
# system account. MUST run as root (on the workstation: via the privileged chroot pattern).
# Usage: install_landing_helper.sh <repo>/scripts/fork/upstream_sync/upstream_sync_land.py
set -euo pipefail

src="${1:?path to upstream_sync_land.py}"
[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
adam_home="/home/adam.durham"

if ! id -u upstream-sync >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/upstream-sync --create-home --shell /usr/sbin/nologin upstream-sync
fi
install -d -m 0700 -o upstream-sync -g upstream-sync /var/lib/upstream-sync /var/lib/upstream-sync/keys
for pair in "hermes_upstream_sync_signing:signing" "hermes_upstream_sync_deploy:deploy"; do
  old="${pair%%:*}"; new="${pair##*:}"
  if [ -f "$adam_home/.ssh/$old" ]; then
    install -m 0600 -o upstream-sync -g upstream-sync "$adam_home/.ssh/$old" "/var/lib/upstream-sync/keys/$new"
  fi
done
if [ -f "$adam_home/.ssh/hermes_upstream_sync_signing.pub" ]; then
  install -m 0644 -o upstream-sync -g upstream-sync "$adam_home/.ssh/hermes_upstream_sync_signing.pub" \
    /var/lib/upstream-sync/keys/signing.pub
fi
if [ -f "$adam_home/.ssh/known_hosts" ]; then
  install -m 0600 -o root -g root "$adam_home/.ssh/known_hosts" /var/lib/upstream-sync/known_hosts
fi
install -m 0755 -o root -g root "$src" /usr/local/sbin/upstream-sync-land
printf '%s\n' 'adam.durham ALL=(root) NOPASSWD: /usr/local/sbin/upstream-sync-land' \
  > /etc/sudoers.d/upstream-sync-land
chmod 0440 /etc/sudoers.d/upstream-sync-land
visudo -cf /etc/sudoers.d/upstream-sync-land >/dev/null
# Remove the private keys from the owner's home; the public signing key stays for verification.
rm -f "$adam_home/.ssh/hermes_upstream_sync_signing" "$adam_home/.ssh/hermes_upstream_sync_deploy"
echo "installed /usr/local/sbin/upstream-sync-land and moved bot keys to upstream-sync"
