"""``HERMES_MANAGED_STRICT`` is a launch-only key: only the launch environment may set it.

The polaris launcher starts hermes with ``HERMES_MANAGED_STRICT=1``. Every user-writable layer used
to be able to turn it back off (``HERMES_MANAGED_STRICT=0`` in ``~/.hermes/.env``), which made
strict mode advisory: a broken managed scope then failed open again. The kanban worker's env
allowlist also dropped the key, so a worker's cold-started gateway ran without it.
"""

import os

import pytest

from hermes_cli import config, managed_scope
from hermes_cli.env_loader import load_hermes_dotenv
from hermes_cli.kanban_worker_env import worker_client_env
from hermes_constants import LAUNCH_ONLY_ENV_KEYS, is_launch_only_env_key


@pytest.fixture
def strict_scope(tmp_path, monkeypatch):
    """A strict-mode process whose managed config.yaml is broken, and a user home to plant things in."""
    home = tmp_path / "home"
    home.mkdir()
    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "config.yaml").write_text("not: [valid", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(managed))
    monkeypatch.setenv(managed_scope.STRICT_ENV, "1")
    managed_scope.invalidate_managed_cache()
    yield home, managed
    managed_scope.invalidate_managed_cache()
    config.invalidate_env_cache()


def test_strict_env_is_launch_only():
    assert managed_scope.STRICT_ENV in LAUNCH_ONLY_ENV_KEYS
    assert is_launch_only_env_key("hermes_managed_strict")  # Windows env names are case-insensitive


def test_user_dotenv_cannot_switch_strict_mode_off(strict_scope):
    home, _managed = strict_scope
    (home / ".env").write_text("HERMES_MANAGED_STRICT=0\nhermes_managed_strict=0\n", encoding="utf-8")

    with pytest.raises(managed_scope.ManagedScopeError):
        load_hermes_dotenv(hermes_home=home)  # the broken managed scope still refuses to run

    assert os.environ["HERMES_MANAGED_STRICT"] == "1"
    assert managed_scope.strict_mode() is True


def test_user_dotenv_cannot_switch_strict_mode_on_either(tmp_path, monkeypatch):
    """Not a bypass but the same rule: only the launch environment decides, a ``.env`` never does."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text("HERMES_MANAGED_STRICT=1\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.delenv(managed_scope.STRICT_ENV, raising=False)

    load_hermes_dotenv(hermes_home=home)

    assert managed_scope.STRICT_ENV not in os.environ


def test_env_writers_refuse_and_keep_the_launch_value(strict_scope):
    home, _managed = strict_scope
    with pytest.raises(ValueError):
        config.save_env_value("HERMES_MANAGED_STRICT", "0")
    assert os.environ["HERMES_MANAGED_STRICT"] == "1"

    (home / ".env").write_text("HERMES_MANAGED_STRICT=0\n", encoding="utf-8")
    config.remove_env_value("HERMES_MANAGED_STRICT")
    assert os.environ["HERMES_MANAGED_STRICT"] == "1"


def test_kanban_worker_env_keeps_strict_mode(tmp_path):
    """A worker client (and the gateway it cold-starts) inherits the dispatcher's fail-closed switch."""
    env = {"PATH": "/bin", "HERMES_MANAGED_STRICT": "1", "SERVICE_TOKEN": "t"}
    assert worker_client_env(env, tmp_path / "assignee") == {"PATH": "/bin", "HERMES_MANAGED_STRICT": "1"}
