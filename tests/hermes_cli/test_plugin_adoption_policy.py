"""Dependency adoption (``adopt_published_for``) never runs ahead of the plugin policy.

Before importing a user plugin by directory the loaders move the process onto a dependency generation
published since boot. That must only ever happen for a plugin the policy lets in: a user directory closed by
``plugins.allow_user_dir: false`` (unless allowlisted) and a plugin named by ``plugins.disabled`` (exact name
or ``fnmatch`` pattern) are refused first, so adoption is never attempted and the plugin's code never runs.
Each case has a control (no policy) proving the spy sees the call and the marker is written when it loads.
"""
import logging
import sys

import pytest

import hermes_yaml as yaml


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    (home / "plugins").mkdir(parents=True)
    markers = tmp_path / "markers"
    markers.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "os-home"))
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv("HERMES_MANAGED_DIR", raising=False)
    adopted = []
    from hermes_cli import plugins_loader
    monkeypatch.setattr(plugins_loader, "adopt_published_for", lambda plugin_dir: adopted.append(plugin_dir.name))
    before = set(sys.modules)
    yield home, markers, adopted
    for name in set(sys.modules) - before:
        if "probe_adopt" in name:
            sys.modules.pop(name, None)


def _plugin(home, markers, name, kind):
    d = home / "plugins" / name
    d.mkdir(parents=True)
    (d / "plugin.yaml").write_text(yaml.safe_dump({"name": name, "kind": kind, "version": "0.1"}), encoding="utf-8")
    (d / "__init__.py").write_text(
        f"open({str(markers / name)!r}, 'w').write('imported')\n# register_memory_provider\ndef register(ctx):\n    pass\n",
        encoding="utf-8")
    return d


def _config(home, **plugins):
    import hermes_cli.config as cfg
    (home / "config.yaml").write_text(yaml.safe_dump({"plugins": plugins}), encoding="utf-8")
    cfg._LOAD_CONFIG_CACHE.clear()
    cfg._RAW_CONFIG_CACHE.clear()


def _load_user_module(plugin_dir):
    from plugins.plugin_loader import load_plugin_module

    return load_plugin_module(f"probe_adopt_ns.{plugin_dir.name}", plugin_dir, parents=(),
                              logger=logging.getLogger("probe_adopt"), synthetic_namespace="probe_adopt_ns")


def test_the_directory_loader_adopts_only_for_an_open_user_directory(env):
    home, markers, adopted = env
    plugin_dir = _plugin(home, markers, "probe_adopt_open", "standalone")
    _config(home)
    assert _load_user_module(plugin_dir) is not None
    assert adopted == ["probe_adopt_open"] and (markers / "probe_adopt_open").exists()  # control

    closed = _plugin(home, markers, "probe_adopt_closed", "standalone")
    _config(home, allow_user_dir=False)
    adopted.clear()
    assert _load_user_module(closed) is None
    assert adopted == [] and not (markers / "probe_adopt_closed").exists()

    _config(home, allow_user_dir=False, user_dir_allowlist=["probe_adopt_closed"])
    assert _load_user_module(closed) is not None  # the allowlist reopens exactly that directory
    assert adopted == ["probe_adopt_closed"]


def test_provider_discovery_gates_before_adoption(env):
    import providers

    home, markers, adopted = env
    plugin_dir = _plugin(home, markers, "probe_adopt_provider", "model-provider")
    _config(home)
    providers._import_plugin_dir(plugin_dir, "user", home_key="probe-adopt-a")
    assert adopted == ["probe_adopt_provider"] and (markers / "probe_adopt_provider").exists()  # control

    for name, policy in (("probe_adopt_p_closed", {"allow_user_dir": False}),
                         ("probe_adopt_p_glob", {"disabled": ["probe_adopt_p_g*"]}),
                         ("probe_adopt_p_exact", {"disabled": ["probe_adopt_p_exact"]})):
        denied = _plugin(home, markers, name, "model-provider")
        _config(home, **policy)
        adopted.clear()
        providers._import_plugin_dir(denied, "user", home_key=f"probe-adopt-{name}")
        assert adopted == [] and not (markers / name).exists(), name


def test_memory_provider_gates_before_adoption(env):
    from plugins.memory import load_memory_provider

    home, markers, adopted = env
    _plugin(home, markers, "probe_adopt_memory", "exclusive")
    _config(home)
    load_memory_provider("probe_adopt_memory")
    assert "probe_adopt_memory" in adopted and (markers / "probe_adopt_memory").exists()  # control

    for name, policy in (("probe_adopt_m_closed", {"allow_user_dir": False}),
                         ("probe_adopt_m_glob", {"disabled": ["probe_adopt_m_g*"]})):
        _plugin(home, markers, name, "exclusive")
        _config(home, **policy)
        adopted.clear()
        assert load_memory_provider(name) is None
        assert adopted == [] and not (markers / name).exists(), name
