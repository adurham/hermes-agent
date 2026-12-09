# Foreman overlay

Foreman is installed from the plugin catalog (`PedValme/foreman`, **0.2.1**, pinned
`163097dbc00`), not as a git checkout: its code lives only in `~/.hermes/plugins/foreman`. An edit
made there is invisible to this repository and is lost when the plugin is reinstalled, so local
fixes live here as patches against that pin and are re-applied with `apply.sh`.

```bash
scripts/fork/foreman_overlay/apply.sh --dry-run   # test each patch against the installed plugin
scripts/fork/foreman_overlay/apply.sh             # apply; skips patches already in place
```

`FOREMAN_PLUGIN=/path/to/foreman` overrides the target (default `~/.hermes/plugins/foreman`).

## Patches

| Patch | Fix |
|---|---|
| `0001-compact-notes-handle-plain-strings.patch` | `detector.compact_notes()` formatted every SARIF note as a finding object; the list also carries plain error strings ("could not read the SARIF report …"), so the first string raised `AttributeError: 'str' object has no attribute 'location'` inside `gate_command` — logged as `foreman: pre_tool_call failed`, degrading the commit gate to an approval prompt instead of reporting its findings. Now formats by shape. |

A patch stops applying when the catalog pin moves; at that point re-check the upstream file and
either rebase the patch or drop it if the fix landed upstream. After applying, the running gateway
keeps the old module until it restarts (`hermes update` or the next boot).
