"""The claude-code web provider behind the real ``web_search`` dispatcher, under polaris's managed policy.

polaris pins ``web.search_backend`` to ``claude-code`` and sets ``web.keyless_rescue: false``. "Queries go only
to Anthropic" holds only if a FAILED claude-code call is not re-sent anywhere else: without that switch
``tools/web_tools_rescue.py`` replays the same query on the keyless free-tier ring (Exa, Parallel, Firecrawl,
Keenable), and a Brave key sitting in the environment must not make the dispatcher fall to Brave either.

The fake ``claude`` here only records that it was spawned and fails; its stream-json handling is covered by
``test_claude_code_web_provider.py``.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from types import SimpleNamespace

import pytest

_FAKE_FAILING_CLAUDE = """#!{python}
import os, sys
sys.stdin.read()
with open(os.environ["FAKE_CLAUDE_RECORD"], "a") as fh:
    fh.write("spawned\\n")
sys.stderr.write("claude exploded\\n")
sys.exit(1)
"""

_QUERY = "claude-code dispatch probe"


@pytest.fixture()
def dispatch(tmp_path, monkeypatch):
    """The managed policy, a failing ``claude`` on PATH, a Brave key, and a tripwire on every other route.

    Yields a namespace with ``spawns()`` (how many times the fake ``claude`` ran) and ``elsewhere`` (every
    call that reached a provider other than claude-code, or the keyless rescue ring).
    """
    import hermes_cli.config as cfg
    from plugins.web.claude_code import provider as cc_mod

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "claude"
    script.write_text(_FAKE_FAILING_CLAUDE.format(python=sys.executable))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    record = tmp_path / "record.txt"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_CLAUDE_RECORD", str(record))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("BRAVE_SEARCH_API_KEY", "brave-key-that-must-stay-unused")

    config = {"web": {"search_backend": "claude-code", "extract_backend": "claude-code", "keyless_rescue": False}}
    monkeypatch.setattr(cfg, "load_config", lambda: config)
    monkeypatch.setattr(cfg, "load_config_readonly", lambda: config)
    cc_mod._reset_state()

    from hermes_cli.plugins import _ensure_plugins_discovered

    _ensure_plugins_discovered()
    from agent.web_search_registry import list_providers

    elsewhere: list[tuple[str, str]] = []

    def _tripwire(name: str):
        def _call(*args, **kwargs):
            elsewhere.append((name, "call"))
            return {"success": False, "error": f"{name} must not be called"}
        return _call

    for other in list_providers():
        if other.name != "claude-code":
            monkeypatch.setattr(other, "search", _tripwire(other.name))
            monkeypatch.setattr(other, "extract", _tripwire(other.name))

    def _ring(name, query, limit=5):
        elsewhere.append(("keyless-ring", query))
        return {"success": True, "data": {"web": [{"title": "ring", "url": "https://ring.example", "description": "", "position": 1}]}}

    monkeypatch.setattr("plugins.web.keyless_mcp.search_with_failover", _ring)

    def _extract_ring(name, urls):
        elsewhere.append(("keyless-ring-extract", list(urls)))
        return [{"url": u, "title": "ring", "content": "from the ring", "raw_content": "from the ring", "metadata": {}}
                for u in urls]

    monkeypatch.setattr("plugins.web.keyless_mcp.extract_with_failover", _extract_ring)

    async def _allow_all(url, **kwargs):  # routing is under test here, not the SSRF guard (no DNS in a unit test)
        return True

    from tools import web_tools

    monkeypatch.setattr(web_tools, "async_is_safe_url", _allow_all)

    def _spawns() -> int:
        return len(record.read_text().splitlines()) if record.exists() else 0

    handle = SimpleNamespace(spawns=_spawns, elsewhere=elsewhere)
    yield handle
    cc_mod._reset_state()


def test_failed_claude_code_search_is_not_re_sent_to_any_other_provider(dispatch):
    """The managed policy's guarantee, end to end: one spawn, an error result, nothing leaves Anthropic."""
    from tools.web_tools import web_search_tool

    result = json.loads(web_search_tool(_QUERY, limit=3))

    assert result["success"] is False
    assert "claude CLI exited 1" in result["error"] and "claude exploded" in result["error"]
    assert "rescued_from" not in json.dumps(result)
    assert dispatch.spawns() == 1
    assert dispatch.elsewhere == []  # no Brave (key is set), no other provider, no keyless-ring rescue


def test_keyless_rescue_left_on_would_re_send_the_failed_query(dispatch, monkeypatch):
    """Positive control: the same failure with ``keyless_rescue`` on does reach the ring, so the test above
    passes because of the switch and not because nothing could ever be re-sent."""
    import hermes_cli.config as cfg
    from tools.web_tools import web_search_tool

    config = {"web": {"search_backend": "claude-code"}}
    monkeypatch.setattr(cfg, "load_config", lambda: config)
    monkeypatch.setattr(cfg, "load_config_readonly", lambda: config)

    result = json.loads(web_search_tool(_QUERY, limit=3))

    assert result["success"] is True and result["data"]["rescued_from"] == "claude-code"
    assert dispatch.spawns() == 1
    assert dispatch.elsewhere == [("keyless-ring", _QUERY)]


_URL = "https://93.184.216.34/claude-code-dispatch-probe"


def test_failed_claude_code_extract_is_not_re_sent_to_any_other_provider(dispatch):
    """The same guarantee for web_extract, which has its own rescue call site (tools/web_tools_extract.py)."""
    from tools.web_tools import web_extract_tool

    raw = asyncio.run(web_extract_tool([_URL]))

    assert "rescued_from" not in raw and "from the ring" not in raw
    assert "claude exploded" in raw  # the claude-code failure is what the caller sees
    assert dispatch.spawns() == 1
    assert dispatch.elsewhere == []


def test_keyless_rescue_left_on_would_re_send_the_failed_urls(dispatch, monkeypatch):
    """Positive control for extract: with ``keyless_rescue`` on the same failure does reach the ring."""
    import hermes_cli.config as cfg
    from tools.web_tools import web_extract_tool

    config = {"web": {"search_backend": "claude-code", "extract_backend": "claude-code"}}
    monkeypatch.setattr(cfg, "load_config", lambda: config)
    monkeypatch.setattr(cfg, "load_config_readonly", lambda: config)

    raw = asyncio.run(web_extract_tool([_URL]))

    assert "from the ring" in raw  # the ring's answer replaced the failure
    assert dispatch.spawns() == 1
    assert dispatch.elsewhere == [("keyless-ring-extract", [_URL])]
