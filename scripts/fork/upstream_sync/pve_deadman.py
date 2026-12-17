#!/usr/bin/env python3
import datetime
import json
import os
import pathlib
import sys
import time
import urllib.request

HOME = pathlib.Path('/root')
ENV = HOME / '.hermes-deadman.env'
STATE = HOME / '.hermes-deadman.state'
URL = 'https://api.github.com/repos/adurham/hermes-deadman/contents/heartbeat.json?ref=heartbeat'


def notify(msg):
    vals = {}
    for line in ENV.read_text(encoding="utf-8-sig").splitlines():
        if '=' in line and not line.startswith('#'):
            k, v = line.split('=', 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    token = vals.get('DISCORD_BOT_TOKEN')
    chan = vals.get('DISCORD_HOME_CHANNEL')
    req = urllib.request.Request(
        f'https://discord.com/api/v10/channels/{chan}/messages',
        data=json.dumps({'content': msg}).encode(),
        headers={'Authorization': f'Bot {token}', 'Content-Type': 'application/json',
                 'User-Agent': 'hermes-pve-deadman/1.0'}, method='POST')
    urllib.request.urlopen(req, timeout=20).read()


def alert(kind, msg):
    st = json.loads(STATE.read_text(encoding="utf-8-sig")) if STATE.exists() else {}
    if time.time() - st.get(kind, 0) < 6 * 3600:
        return False
    notify(msg)
    st[kind] = time.time()
    STATE.write_text(json.dumps(st), encoding="utf-8")
    return True


def install():
    pathlib.Path('/etc/cron.d/upstream-deadman').write_text(
        '*/15 * * * * root /usr/bin/python3 /root/d.py >> /var/log/upstream-deadman.log 2>&1\n',
        encoding='utf-8')
    os.chmod('/etc/cron.d/upstream-deadman', 0o644)
    print('installed')
    return 0


def age(s):
    try:
        return (datetime.datetime.now(datetime.UTC)
                - datetime.datetime.fromisoformat(s)).total_seconds() / 3600
    except Exception:  # health: allow BLE001 -- a malformed timestamp must never stop the heartbeat check
        return 999


if __name__ == '__main__':
    if '-i' in sys.argv:
        sys.exit(install())
    try:
        req = urllib.request.Request(URL, headers={'User-Agent': 'hermes-pve-deadman/1.0',
                                                   'Accept': 'application/vnd.github.raw+json'})
        data = json.load(urllib.request.urlopen(req, timeout=20))
    except Exception as e:  # health: allow BLE001 -- report any fetch/parse failure to Discord, never crash cron silently
        alert('unreachable', f'hermes-deadman PVE: cannot read heartbeat ({e})')
        print('unreachable')
        sys.exit(0)
    upd = data.get('updated_at', '')
    st = data.get('state') or {}
    a = age(upd)
    b = age(st.get('last_success', ''))
    if a > 3:
        alert('stale', f'hermes-deadman PVE: workstation heartbeat is {a:.1f}h old (updated_at {upd})')
    if b > 14:
        alert('sync', f'hermes-deadman PVE: upstream-sync last_success is {b:.1f}h old ({st.get("last_success")})')
    print('ok', round(a, 1), round(b, 1))
