"""``hermes pause --restart-token`` / ``hermes resume --restart-token`` — the CLI half.

The owner's ``hermes_safe_restart.sh`` tags its ESTOP sentinel so the gateway boot that completes
the restart lifts it. The sentinel machinery itself lives in ``agent/estop.py`` (a separate
port); these tests pin the CLI contract and that an untagged pause never grows a tag, so the
plain pause/resume path keeps working on a tree without that half.
"""

from __future__ import annotations

import argparse

import pytest

from hermes_cli.subcommands import pause as pause_cli


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    pause_cli.build_pause_parser(parser.add_subparsers())
    return parser


def test_pause_and_resume_parsers_accept_a_restart_token():
    pause_args = _parser().parse_args(["pause", "--reason", "safe restart", "--restart-token", "tok-1"])
    assert pause_args.restart_token == "tok-1"
    assert pause_args.func is pause_cli.cmd_pause

    resume_args = _parser().parse_args(["resume", "--restart-token", "tok-1"])
    assert resume_args.restart_token == "tok-1"
    assert resume_args.func is pause_cli.cmd_resume


def test_plain_pause_still_engages_without_the_restart_keyword(monkeypatch, capsys):
    from agent import estop

    calls = {}

    def fake_engage(reason=None, **kwargs):
        calls["reason"] = reason
        calls["kwargs"] = kwargs
        return "/tmp/ESTOP"

    monkeypatch.setattr(estop, "engage", fake_engage)
    monkeypatch.setattr(estop, "is_engaged", lambda: False)
    monkeypatch.setattr(estop, "get_state", lambda: {"reason": "operator"})

    assert pause_cli.cmd_pause(argparse.Namespace(reason="operator")) == 0
    assert calls == {"reason": "operator", "kwargs": {}}


def test_tagged_pause_passes_the_token_to_engage(monkeypatch):
    from agent import estop

    calls = {}

    def fake_engage(reason=None, **kwargs):
        calls["reason"] = reason
        calls["kwargs"] = kwargs
        return "/tmp/ESTOP"

    monkeypatch.setattr(estop, "engage", fake_engage)
    monkeypatch.setattr(estop, "is_engaged", lambda: False)
    monkeypatch.setattr(estop, "get_state", lambda: {"reason": "safe restart"})
    monkeypatch.setattr(pause_cli, "_estop_takes_restart_token", lambda: True)

    assert pause_cli.cmd_pause(argparse.Namespace(reason="safe restart", restart_token="tok-1")) == 0
    assert calls == {"reason": "safe restart", "kwargs": {"restart_token": "tok-1"}}


def test_tagged_pause_refuses_when_estop_lacks_restart_support(monkeypatch, capsys):
    from agent import estop

    called = []
    monkeypatch.setattr(estop, "engage", lambda *a, **kw: called.append((a, kw)) or "/tmp/ESTOP")
    monkeypatch.setattr(estop, "is_engaged", lambda: False)
    monkeypatch.setattr(estop, "get_state", dict)
    monkeypatch.setattr(pause_cli, "_estop_takes_restart_token", lambda: False)

    assert pause_cli.cmd_pause(argparse.Namespace(reason="safe restart", restart_token="tok-1")) == 1
    assert called == []
    assert "does not support" in capsys.readouterr().out


def test_tagged_resume_lifts_only_its_own_token(monkeypatch, capsys):
    from agent import estop

    released = []
    monkeypatch.setattr(estop, "release_restart",
                        lambda tag: released.append(tag) or f"/tmp/ESTOP#{tag}", raising=False)
    monkeypatch.setattr(estop, "disengage", lambda: pytest.fail("a tagged resume must not lift an operator pause"))

    assert pause_cli.cmd_resume(argparse.Namespace(restart_token="tok-1")) == 0
    assert released == ["tok-1"]
    assert "restart's own sentinel" in capsys.readouterr().out


def test_tagged_resume_reports_when_nothing_carries_the_token(monkeypatch, capsys):
    from agent import estop

    monkeypatch.setattr(estop, "release_restart", lambda tag: None, raising=False)
    monkeypatch.setattr(estop, "disengage", lambda: pytest.fail("a tagged resume must not lift an operator pause"))

    assert pause_cli.cmd_resume(argparse.Namespace(restart_token="tok-1")) == 0
    assert "nothing to lift" in capsys.readouterr().out


def test_plain_resume_still_disengages(monkeypatch):
    from agent import estop

    monkeypatch.setattr(estop, "disengage", lambda: True)
    monkeypatch.setattr(estop, "sentinel_path", lambda: "/tmp/ESTOP")

    assert pause_cli.cmd_resume(argparse.Namespace()) == 0
