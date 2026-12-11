# Seedguard overlay

Seedguard is installed from the plugin catalog (`Investorquab/Seedguard`, v0.1.2, pinned
`889dcb0`), not as a git checkout of this repo: its code lives only in `~/.hermes/plugins/seedguard`.
An edit made there is invisible to this repository and is lost when the plugin is reinstalled, so local
fixes live here as patches against that pin and are re-applied with `apply.sh`.

```bash
scripts/fork/seedguard_overlay/apply.sh --dry-run   # test each patch against the installed plugin
scripts/fork/seedguard_overlay/apply.sh             # apply; skips patches already in place
```

`SEEDGUARD_PLUGIN=/path/to/seedguard` overrides the target (default `~/.hermes/plugins/seedguard`).

## Patches

| Patch | Fix |
|---|---|
| `0001-never-splice-inside-json-escapes-or-tool-args.patch` | A detector match that lands inside a backslash escape (the digits of a `\u2014`, say) was spliced with a placeholder, leaving invalid JSON in stored tool-call arguments; every provider that re-parses them then rejected the whole conversation. Matches inside an escape are skipped, and a splice that would break a JSON argument string is rolled back (or the arguments are replaced by a valid stub). This was a live, uncommitted edit in the plugin dir; it is captured here verbatim. |
| `0002-never-rewrite-opaque-provider-signatures.patch` | The one-time-code detector rewrote a 3-digit run inside a base64 Gemini `thought_signature` (a digit run next to a context word is enough), so the replayed history carried a signature that was no longer base64 and Gemini answered HTTP 400 `invalid ... signature ... corrupt base64`. `signature`, `thought_signature`, `thoughtSignature` and `encrypted_content` join `SKIP_KEYS`: provider-signed blobs are verified byte-for-byte and must never be rewritten. Adds `tests/test_signature_passthrough.py` (control + Gemini, Google interactions and Anthropic shapes; fails without the fix, passes with it). |

Seedguard's own suite has 7 failures on the pristine pin (`tool_request` / session tests); the overlay
adds none. A patch stops applying when the catalog pin moves: re-check the upstream file and either
rebase the patch or drop it if the fix landed upstream.

## After applying

The running gateway keeps the old module until its plugins are re-discovered (`reload-plugins`) or it
restarts (`hermes update` or the next boot). Callbacks a plugin already wired into platform adapters
outlive a reload, so those pick the change up only on a restart.
