"""The fork's behavioural gate for ``hermes update``: contract + boot-path tests.

The fork deploys by *starting this checkout*: ``hermes-gateway`` and
``hermes-desktop-serve`` import the tree ``hermes update`` leaves on disk.  A
release merge that resolves cleanly and still drops a symbol the boot path
calls is therefore a production outage, not a failing test.  v0.23.5 took
upstream's ``persistence/sqlite/authority/_admission_store.py`` wholesale and
lost the fork's ``order=`` keyword; every gateway boot died with ``TypeError``
for 19 h 36 m (kanban t_03cc93e2, cause table in
``ps5-loader/work/t_a90fbecc/RESULTS.md``).

The fix is three layers, and this module is the only one that can make
"cannot reach deployed main" literally true:

* ``lefthook.yml`` — ``fork contract gate`` before a push.  Bypassable with
  ``--no-verify`` and no help for a GitHub-side merge.
* ``.github/workflows/fork-contract-gate.yml`` — the same list on pull requests
  and pushes to ``main``.  Visibility, and a required check where one can be
  enforced; a direct push to ``main`` is not gated by a check run.
* here — ``hermes update`` runs the list against the tree it fetched and rolls
  back (or refuses to restart) when it is red.

The list is identical in all three places; ``tests/hermes_cli/
test_update_contract_gate.py`` fails when they drift apart.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

#: The exact targeted list the lefthook pre-push job and the fork workflow run.
#: One queue admission contract test (the v0.23.5 regression), the authority
#: contract suite, and the real-store STARTUP-path test.
#:
#: Ported onto v1.0.0: the queued-head parity test and the startup real-store
#: test arrive with the S5 gateway/persistence port (they do not exist on the
#: pure v1.0.0 tree yet).  The gate skips individually missing paths, so until
#: that branch merges it judges ``tests/contracts/authority`` alone and NAMES
#: the two it could not run; after the merge all three run.  Keep the list in
#: step with ``lefthook.yml`` / ``.github/workflows/fork-contract-gate.yml``
#: (ported by S7) — the drift test below checks every layer that exists.
#:
#: Everything after the first three, bar the two ``claude_code`` web provider suites at the end, guards the managed-scope capabilities the polaris launcher
#: requires (``REQUIRED_FORK_CAPABILITIES``), one suite per declared name or more: the declaration itself, strict
#: mode (and its launch-only switch), layered managed dirs and the ConfigStore surface, ``save_config``
#: keeping the user's values, the raw-config policy readers, blocked features, ``plugins.disabled`` globs,
#: the user-directory allowlist, the toolsets opt-in, and the dashboard plugin API's plugin policy. The
#: declaration test alone guards the names, not the behaviours, so each behaviour has its own suite here. The two
#: web suites guard ``web-provider-claude-code``: the provider, its discovery, and that a failed call (search or
#: extract) is not re-sent to another vendor.
#:
#: The last two guard the ``web-provider-claude-code`` capability: the provider's hardening, parsing, breaker and
#: discovery (``test_claude_code_web_provider.py``), and its behaviour behind the real ``web_search`` dispatcher
#: with ``web.keyless_rescue: false`` (``test_claude_code_web_dispatch.py``).
CONTRACT_TEST_PATHS = (
    "tests/persistence_sqlite/core/test_queued_head_order_parity.py",
    "tests/contracts/authority",
    "tests/gateway/test_startup_detached_recovery_real_store.py",
    # Managed scope: polaris refuses to start a tree that lacks a declared capability, and the v1.0
    # cutover silently dropped them (FORK.md, "Managed scope"). These keep a merge from doing it again.
    "tests/hermes_cli/test_managed_scope_capabilities.py",
    "tests/hermes_cli/test_managed_scope_strict.py",
    "tests/hermes_cli/test_managed_scope_save.py",
    "tests/hermes_cli/test_dashboard_plugin_user_dir_policy.py",
    "tests/hermes_cli/test_managed_scope_layers.py",
    "tests/hermes_cli/test_managed_scope_policy_readers.py",
    "tests/hermes_cli/test_managed_scope_config_store.py",
    "tests/hermes_cli/test_managed_strict_launch_only.py",
    "tests/hermes_cli/test_plugins_disabled_globs.py",
    "tests/hermes_cli/test_plugins_user_dir_allowlist.py",
    "tests/hermes_cli/test_tools_config_plugin_toolsets_opt_in.py",
    "tests/pm/test_blocked_features.py",
    "tests/pm/test_blocked_features_platform_names.py",
    # Web provider: polaris pins web.*backend to claude-code; without this plugin web_search / web_extract fail closed.
    "tests/plugins/web/test_claude_code_web_provider.py",
    "tests/plugins/web/test_claude_code_web_dispatch.py",
)

#: Canonical runner: per-file isolation, hermetic env, provisions the test
#: environment from the checkout's ``uv.lock`` when it is stale.
RUNNER = "scripts/run_tests.sh"

#: A warm environment runs this list in ~1 minute; a cold one first provisions
#: an interpreter and dependency set from ``uv.lock``.  A hang is a failure to
#: prove green, never a pass, but provisioning needs room before it is called.
TIMEOUT_SECONDS = 1800

#: How much of a red run's output travels back into the rollback message.
TAIL_LINES = 30


def _tail(output: str | bytes | None, *, lines: int = TAIL_LINES) -> str:
    if not output:
        return ""
    if isinstance(output, bytes):
        output = output.decode("utf-8", "replace")
    return "\n".join(output.rstrip().splitlines()[-lines:])


def run_contract_gate(root, *, timeout: float = TIMEOUT_SECONDS) -> tuple[bool, str, str]:
    """Run the fork contract list against *root*; return ``(ok, reason, tail)``.

    ``ok`` is False only when the tree was actually judged and failed (or the
    gate could not run at all).  A checkout this gate cannot judge — no
    ``scripts/run_tests.sh`` (a tree older than the runner, a ZIP-restored tree
    without it), no ``bash`` on the host (the Windows ZIP fallback), or none of
    the listed paths — returns True with the reason it skipped, so an install
    is never bricked by a missing tool.  Individually missing *paths* are named
    and skipped: the workflow fails on a deleted test, while the updater must
    still update a tree from before that test existed.
    """
    root = Path(root)
    runner = root / RUNNER
    if not runner.is_file():
        return True, f"skipped: {RUNNER} is not present in this checkout", ""
    bash = shutil.which("bash")
    if bash is None:
        return True, "skipped: bash is not available on this host", ""

    paths = [path for path in CONTRACT_TEST_PATHS if (root / path).exists()]
    missing = [path for path in CONTRACT_TEST_PATHS if path not in paths]
    if not paths:
        return True, "skipped: none of the contract test paths exist in this checkout", ""

    cmd = [bash, str(runner), *paths]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return False, f"timed out after {int(timeout)}s", _tail(exc.stdout) or _tail(exc.stderr)
    except Exception as exc:  # health: allow BLE001 -- a gate that cannot run must refuse, not traceback
        return False, f"the gate could not run: {type(exc).__name__}: {exc}", ""

    if proc.returncode != 0:
        return False, f"{RUNNER} exited {proc.returncode}", _tail((proc.stdout or "") + (proc.stderr or ""))

    reason = f"{len(paths)} path(s) green"
    if missing:
        reason += f" (missing here, not run: {', '.join(missing)})"
    return True, reason, ""
