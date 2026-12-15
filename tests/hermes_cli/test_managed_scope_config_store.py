"""The ConfigStore read/write surface (#151791) honors the managed scope exactly as the old facades did.

``ConfigStore`` is the one layered read API: MERGED and EFFECTIVE carry the administrator's overlay (both
managed layers, ``$HERMES_MANAGED_DIR`` under ``/etc/hermes``), RAW is the user's file as written (callers
that gate on it apply the overlay themselves), ``patch_keys`` refuses a key either layer pins, saving a
store read never copies policy into the user's file, and ``HERMES_MANAGED_STRICT=1`` fails a read closed
when a managed layer is broken. The system directory is a monkeypatched temp dir, as in
``test_managed_scope_layers``.
"""
import pytest

from utils import fast_safe_load

USER = "updates:\n  check: true\nlsp:\n  install_strategy: auto\nagent:\n  max_turns: 11\n"
ENV_LAYER = "lsp:\n  install_strategy: manual\nplugins:\n  disabled: [a]\n"
SYSTEM_LAYER = "updates:\n  check: false\n"


@pytest.fixture
def scope(tmp_path, monkeypatch):
    from hermes_cli import managed_scope
    import hermes_cli.config as cfg

    home, env_dir, system = tmp_path / "home", tmp_path / "env-managed", tmp_path / "etc-hermes"
    for d in (home, env_dir, system):
        d.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(env_dir))
    monkeypatch.delenv("HERMES_MANAGED_STRICT", raising=False)
    monkeypatch.setattr(managed_scope, "_DEFAULT_MANAGED_DIR", system)
    monkeypatch.setattr(managed_scope, "_under_pytest", lambda: False)

    def reset():
        cfg._LOAD_CONFIG_CACHE.clear()
        cfg._RAW_CONFIG_CACHE.clear()
        managed_scope.invalidate_managed_cache()
        from hermes_cli.config_store import ConfigStore
        ConfigStore.clear_all_caches()

    (home / "config.yaml").write_text(USER, encoding="utf-8")
    (env_dir / "config.yaml").write_text(ENV_LAYER, encoding="utf-8")
    (system / "config.yaml").write_text(SYSTEM_LAYER, encoding="utf-8")
    reset()
    yield home, env_dir, system, reset
    reset()


def _stores(home):
    from hermes_cli.config_store import ConfigStore

    return {
        "active": ConfigStore.active(),
        "for_home": ConfigStore.for_home(home),
        "for_path": ConfigStore.for_path(home / "config.yaml"),
    }


@pytest.mark.parametrize("layer", ["merged", "effective"])
@pytest.mark.parametrize("on_error", ["recover", "raise"])
def test_every_overlay_layer_carries_both_managed_layers(scope, layer, on_error):
    home, *_ = scope
    for name, store in _stores(home).items():
        config = store.read(layer, on_error=on_error)
        assert config["updates"]["check"] is False, name            # /etc/hermes beats the user and the env dir
        assert config["lsp"]["install_strategy"] == "manual", name  # the env dir beats the user where /etc is silent
        assert config["plugins"]["disabled"] == ["a"], name          # a leaf only a managed layer sets
        assert config["agent"]["max_turns"] == 11, name              # a user-only leaf survives the overlay


@pytest.mark.parametrize("readonly", [False, True])
def test_a_readonly_read_carries_the_overlay_too(scope, readonly):
    from hermes_cli.config_store import ConfigLayer, ConfigStore

    config = ConfigStore.active().read(ConfigLayer.MERGED, readonly=readonly)
    assert config["updates"]["check"] is False and config["lsp"]["install_strategy"] == "manual"


def test_the_raw_layer_is_the_users_file_as_written(scope):
    """RAW never carries policy (callers that gate on it call ``apply_managed_overlay`` themselves)."""
    from hermes_cli import managed_scope
    from hermes_cli.config_store import ConfigLayer, ConfigStore, OnReadError

    home, *_ = scope
    for on_error in (OnReadError.EMPTY, OnReadError.RECOVER, OnReadError.RAISE):
        raw = ConfigStore.for_home(home).read(ConfigLayer.RAW, on_error=on_error)
        assert raw["updates"]["check"] is True and raw["lsp"]["install_strategy"] == "auto"
        assert "plugins" not in raw
        gated = managed_scope.apply_managed_overlay(raw)
        assert gated["updates"]["check"] is False and gated["plugins"]["disabled"] == ["a"]


def test_another_profiles_store_gets_the_same_overlay(scope, tmp_path):
    from hermes_cli.config_store import ConfigLayer, ConfigStore

    other = tmp_path / "profiles" / "other"
    other.mkdir(parents=True)
    (other / "config.yaml").write_text("updates:\n  check: true\n", encoding="utf-8")
    for layer in (ConfigLayer.MERGED, ConfigLayer.EFFECTIVE):
        config = ConfigStore.for_home(other).read(layer)
        assert config["updates"]["check"] is False
        assert config["plugins"]["disabled"] == ["a"]


def test_editing_a_lower_managed_layer_invalidates_the_cached_read(scope):
    from hermes_cli.config_store import ConfigLayer, ConfigStore

    home, env_dir, _system, _reset = scope
    store = ConfigStore.for_home(home)
    assert store.read(ConfigLayer.MERGED)["plugins"]["disabled"] == ["a"]
    (env_dir / "config.yaml").write_text("plugins:\n  disabled: [a, b]\n", encoding="utf-8")
    assert store.read(ConfigLayer.MERGED)["plugins"]["disabled"] == ["a", "b"]
    assert store.read(ConfigLayer.EFFECTIVE)["plugins"]["disabled"] == ["a", "b"]


@pytest.mark.parametrize("key", ["lsp.install_strategy", "updates.check", "plugins.disabled"])
def test_patch_keys_refuses_a_key_either_managed_layer_pins_and_changes_nothing(scope, key):
    from hermes_cli.config_backend import ConfigLockedError
    from hermes_cli.config_store import ConfigStore

    home, *_ = scope
    before = (home / "config.yaml").read_text(encoding="utf-8")
    store = ConfigStore.for_home(home)
    with pytest.raises(ConfigLockedError):
        store.set_key(key, "x")
    with pytest.raises(ConfigLockedError):
        store.patch_keys(set_keys={"agent.max_turns": 3}, unset_keys=(key,))  # one refusal blocks the batch
    assert (home / "config.yaml").read_text(encoding="utf-8") == before


def test_patch_keys_on_an_unmanaged_key_never_copies_policy_into_the_user_file(scope):
    from hermes_cli.config_store import ConfigLayer, ConfigStore

    home, *_ = scope
    store = ConfigStore.for_home(home)
    store.set_key("agent.max_turns", 3)
    on_disk = fast_safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert on_disk["agent"]["max_turns"] == 3
    assert on_disk["updates"] == {"check": True} and on_disk["lsp"] == {"install_strategy": "auto"}
    assert "plugins" not in on_disk
    assert store.read(ConfigLayer.MERGED)["updates"]["check"] is False  # still pinned on read


def test_saving_a_store_read_keeps_the_users_own_values(scope):
    from hermes_cli.config import save_config
    from hermes_cli.config_store import ConfigLayer, ConfigStore

    home, *_ = scope
    config = ConfigStore.active().read(ConfigLayer.MERGED)
    assert config["updates"]["check"] is False  # the read carries policy ...
    config["agent"]["max_turns"] = 5
    save_config(config)
    on_disk = fast_safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert on_disk["agent"]["max_turns"] == 5   # ... the user's own edit lands ...
    assert on_disk["updates"] == {"check": True}                # ... and every managed leaf stays what the user wrote
    assert on_disk["lsp"] == {"install_strategy": "auto"}
    assert "plugins" not in on_disk


@pytest.mark.parametrize("layer", ["merged", "effective"])
@pytest.mark.parametrize("broken", ["env", "system"])
def test_strict_mode_fails_a_store_read_closed_when_a_managed_layer_is_broken(scope, monkeypatch, layer, broken):
    from hermes_cli import managed_scope
    from hermes_cli.config_store import ConfigStore

    home, env_dir, system, reset = scope
    monkeypatch.setenv("HERMES_MANAGED_STRICT", "1")
    ({"env": env_dir, "system": system}[broken] / "config.yaml").write_text("a: [unclosed\n", encoding="utf-8")
    reset()
    with pytest.raises(managed_scope.ManagedScopeError):
        ConfigStore.for_home(home).read(layer)
    with pytest.raises(managed_scope.ManagedScopeError):
        ConfigStore.active().read(layer)


def test_strict_mode_with_complete_layers_reads_normally(scope, monkeypatch):
    from hermes_cli.config_store import ConfigLayer, ConfigStore

    home, *_ = scope
    monkeypatch.setenv("HERMES_MANAGED_STRICT", "1")
    config = ConfigStore.for_home(home).read(ConfigLayer.MERGED)
    assert config["updates"]["check"] is False and config["lsp"]["install_strategy"] == "manual"


def test_the_live_gate_baseline_changes_when_a_lower_managed_layer_is_edited(scope):
    """Adapters re-read their gate lists when this signature moves; it must watch every managed layer."""
    from gateway.platforms._shared import gate_config_version

    home, env_dir, system, _reset = scope
    baseline = gate_config_version(home)
    assert gate_config_version(home) == baseline
    (env_dir / "config.yaml").write_text(ENV_LAYER + "agent:\n  max_turns: 99\n", encoding="utf-8")
    after_env_edit = gate_config_version(home)
    assert after_env_edit != baseline
    (system / "config.yaml").write_text(SYSTEM_LAYER + "lsp:\n  install_strategy: off\n", encoding="utf-8")
    assert gate_config_version(home) != after_env_edit
