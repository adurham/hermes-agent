"""The ACP startup warm-up must not import a memory provider the plugin policy refuses.

``import_memory_provider_module`` exists so ``hermes acp`` can pay a provider's heavy import on the
main thread. It used to skip the ``plugins.disabled`` check ``load_memory_provider`` makes, so a provider
listed there (by name, by glob, or in the administrator's managed policy) still had its module-level code
run at ACP startup. The ``plugins.allow_user_dir: false`` cases were already refused by the plugin loader
(``plugin_loader.load_plugin_module``); they are here as a regression guard, not as a fix.
"""

import json
import sys

import pytest

from plugins import memory as memory_plugins

MARKER = "_warmpolicy_marker"


@pytest.fixture
def user_provider(tmp_path, monkeypatch):
    """A user-directory memory provider whose import leaves a marker in ``sys.modules``."""
    home = tmp_path / "home"
    provider = home / "plugins" / "warmprov"
    provider.mkdir(parents=True)
    (provider / "__init__.py").write_text(
        f"import sys\nsys.modules[{MARKER!r}] = True\n"
        "from agent.memory_provider import MemoryProvider  # what marks a directory as a memory provider\n"
        "def register(ctx):\n    pass\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_MANAGED_DIR", raising=False)
    monkeypatch.setattr(memory_plugins, "_NATIVE_WARM_IMPORTS", (), raising=False)
    monkeypatch.setattr(memory_plugins, "_external_source_dirs", lambda: [home / "plugins"])
    sys.modules.pop(MARKER, None)
    yield home
    sys.modules.pop(MARKER, None)
    for name in [m for m in sys.modules if "warmprov" in m]:
        sys.modules.pop(name, None)


def _write(path, doc):
    path.mkdir(parents=True, exist_ok=True)
    (path / "config.yaml").write_text(json.dumps(doc), encoding="utf-8")  # JSON is YAML


def _reset_caches():
    import hermes_cli.config as cfg
    from hermes_cli import managed_scope

    cfg._LOAD_CONFIG_CACHE.clear()
    cfg._RAW_CONFIG_CACHE.clear()
    managed_scope.invalidate_managed_cache()


def test_control_unrestricted_provider_is_warmed(user_provider):
    _write(user_provider, {})
    _reset_caches()
    assert memory_plugins.import_memory_provider_module("warmprov") is True
    assert sys.modules.get(MARKER) is True


@pytest.mark.parametrize(
    "plugins_cfg",
    [
        {"disabled": ["warmprov"]},
        {"disabled": ["warm*"]},  # a glob, which the plugin commands never write but the policy may
        {"allow_user_dir": False},
    ],
    ids=["disabled-by-name", "disabled-by-glob", "user-dir-closed"],
)
def test_warmup_never_runs_a_policy_refused_provider(user_provider, plugins_cfg):
    _write(user_provider, {"plugins": plugins_cfg})
    _reset_caches()
    assert memory_plugins.import_memory_provider_module("warmprov") is False
    assert MARKER not in sys.modules


def test_user_dir_allowlist_opens_the_closed_directory_for_the_warmup_too(user_provider):
    _write(user_provider, {"plugins": {"allow_user_dir": False, "user_dir_allowlist": ["warmprov"]}})
    _reset_caches()
    assert memory_plugins.import_memory_provider_module("warmprov") is True
    assert sys.modules.get(MARKER) is True


def test_managed_policy_disable_beats_the_users_own_config(user_provider, tmp_path, monkeypatch):
    """The administrator's ``plugins.disabled`` (a glob) refuses the provider the user did not disable."""
    _write(user_provider, {})
    managed = tmp_path / "managed"
    _write(managed, {"plugins": {"disabled": ["warm*"]}})
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(managed))
    _reset_caches()
    assert memory_plugins.import_memory_provider_module("warmprov") is False
    assert MARKER not in sys.modules
