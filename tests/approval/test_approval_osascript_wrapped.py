"""The osascript program that IS visible behind one ssh hop, and who may judge it.

The owner drives his Mac from a Linux box over ssh, so every AppleScript he runs arrives as a
carrier payload. Reading that one hop back turns a class that can never be reviewed into one a
human — or, when the operator opts in, the guardian LLM — can actually judge. What is pinned
here:

* detection: a benign, fully visible ``-e`` program behind exactly one ssh hop is its own class;
  a risky program, a script file, an expansion, an unquoted payload, a second hop and every
  other carrier keep the unreviewable class they have today;
* the gate: that class reaches a human unless ``approvals.smart_judgeable_classes`` names it,
  an unknown id voids the whole list, and the risky/unreviewable classes never reach the
  guardian however the list is written;
* scope: every osascript class is one command per answer — no session grant, no permanent one.
"""

import pytest

from approval import context as approval_context
from approval import gate as approval_module
from approval.gate import check_all_command_guards, detect_dangerous_command
from approval.detection.applescript import (
    OSASCRIPT_LITERAL_WRAPPED_DESCRIPTION,
    OSASCRIPT_OPAQUE_DESCRIPTION,
    OSASCRIPT_RISKY_DESCRIPTION,
)
from approval.smart import smart_judgeable_classes

WRAPPED = OSASCRIPT_LITERAL_WRAPPED_DESCRIPTION
OPAQUE = OSASCRIPT_OPAQUE_DESCRIPTION
RISKY = OSASCRIPT_RISKY_DESCRIPTION

MAC = "macbook-jump"


def ssh(payload: str, host: str = MAC) -> str:
    return f"ssh {host} '{payload}'"


BENIGN = 'osascript -e "tell application \\"Mail\\" to get name of every account"'
RISKY_PAYLOAD = 'osascript -e "quit app \\"Hermes\\""'


@pytest.mark.parametrize("command", [
    ssh(BENIGN),
    # Options before the host, and a user@host with a key file.
    "ssh -o BatchMode=yes -i ~/.ssh/id_mac_fleet adam@100.66.19.20 'osascript -e \"get name of me\"'",
    # Other remote work beside the AppleScript: the guardian sees the whole line.
    ssh('pkill -f MacOS/Telescope; sleep 1; osascript -e "get name of me"'),
    ssh('cp ~/dist/Telescope /Applications/Telescope.app/Contents/MacOS/ && codesign --force --deep -s - '
        '/Applications/Telescope.app && osascript -e "get name of me"'),
    # A redirect whose target only expands a value does not hide the program.
    ssh('osascript -e "get name of me" > "$HOME/name.txt"'),
])
def test_visible_program_behind_one_ssh_hop_is_its_own_class(command):
    assert detect_dangerous_command(command)[1] == WRAPPED, command


@pytest.mark.parametrize("command", [
    # A risky verb behind the same hop keeps the unreviewable class: the guardian's APPROVE is
    # not the consent of the person whose unsaved document it can discard (#141346).
    ssh(RISKY_PAYLOAD),
    ssh('osascript -e "tell application \\"Keynote\\" to close front document saving no"'),
    'ssh mac "osascript -e \'quit app Keynote\'"',
    # The program is not on this command line.
    ssh('osascript /tmp/x.applescript'),
    ssh('osascript -e "$SCRIPT"'),
    ssh('osascript <<EOF\ntell app "$APP" to get name\nEOF'),
    # An unquoted payload is re-tokenised by the remote shell.
    f"ssh {MAC} osascript -e quit",
    # A second hop: only one payload can be read back with confidence.
    "ssh a 'ssh b \"osascript -e quit\"'",
    # Every other carrier stays unreviewable.
    'sh -c "osascript -e \'get name of me\'"',
    'xargs -I{} osascript -e {} < cmds.txt',
    # Two invocations, one of them hidden.
    ssh('osascript -e "get name of me"; osascript /tmp/x.applescript'),
])
def test_everything_else_stays_unreviewable(command):
    assert detect_dangerous_command(command)[1] == OPAQUE, command


def test_a_plain_ssh_payload_mentioning_the_word_is_not_flagged():
    assert detect_dangerous_command("ssh mac 'ls ~/osascript-notes'") == (False, None, None)


def test_bare_literal_program_is_still_unflagged():
    assert detect_dangerous_command("osascript -e 'get name of me'") == (False, None, None)


@pytest.fixture
def smart_mode(monkeypatch):
    """Interactive smart mode with a guardian that APPROVEs everything and records its calls."""

    def configure(classes=(), verdict="approve"):
        monkeypatch.setenv("HERMES_SESSION_KEY", "test-osascript-wrapped")
        monkeypatch.setenv("HERMES_INTERACTIVE", "1")
        for name in ("HERMES_EXEC_ASK", "HERMES_GATEWAY_SESSION", "HERMES_CRON_SESSION", "HERMES_YOLO_MODE"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(approval_context, "_get_approval_mode", lambda: "smart")
        monkeypatch.setattr(approval_context, "_get_approval_config",
                            lambda: {"smart_judgeable_classes": list(classes)})
        monkeypatch.setattr(approval_module, "_YOLO_MODE_FROZEN", False)
        smart_judgeable_classes.cache_clear()
        calls = []

        def guardian(command, *_args, **_kwargs):
            calls.append(command)
            return verdict

        monkeypatch.setattr(approval_module, "_smart_verdict", guardian)
        approval_module.clear_session("test-osascript-wrapped")
        approval_module._permanent_approved.clear()
        return calls

    yield configure
    smart_judgeable_classes.cache_clear()


def test_default_config_sends_the_class_to_a_human_never_the_guardian(smart_mode):
    calls = smart_mode()  # empty list = today's behaviour
    prompts = []

    def human(command, description, **kwargs):
        prompts.append(kwargs)
        return "deny"

    result = check_all_command_guards(ssh(BENIGN), "local", approval_callback=human)

    assert calls == []
    assert len(prompts) == 1
    assert prompts[0]["allow_session"] is False
    assert prompts[0]["allow_permanent"] is False
    assert result["approved"] is False


def test_opted_in_the_guardian_judges_one_command_and_nothing_is_persisted(smart_mode):
    calls = smart_mode(["osascript.literal_wrapped"])

    first = check_all_command_guards(ssh(BENIGN), "local", approval_callback=lambda *a, **k: "deny")
    assert first["approved"] is True and first.get("smart_approved") is True
    # A one-byte change is a different command: the guardian is asked again, nothing was remembered.
    second = check_all_command_guards(ssh(BENIGN + " "), "local", approval_callback=lambda *a, **k: "deny")
    assert second["approved"] is True
    assert len(calls) == 2, calls


def test_opted_in_an_escalation_still_offers_only_one_command(smart_mode):
    smart_mode(["osascript.literal_wrapped"], verdict="escalate")
    prompts = []

    def human(command, description, **kwargs):
        prompts.append(kwargs)
        return "session"  # an older client may still return a broader scope

    assert check_all_command_guards(ssh(BENIGN), "local", approval_callback=human)["approved"] is True
    assert check_all_command_guards(ssh(BENIGN), "local", approval_callback=human)["approved"] is True
    assert len(prompts) == 2, "the same command must be asked again: no session grant for this class"
    assert prompts[0]["allow_session"] is False and prompts[0]["allow_permanent"] is False


@pytest.mark.parametrize("command", [ssh(RISKY_PAYLOAD), ssh("osascript /tmp/x.applescript")])
def test_opted_in_the_risky_and_unreviewable_classes_still_never_reach_the_guardian(smart_mode, command):
    calls = smart_mode(["osascript.literal_wrapped"])
    check_all_command_guards(command, "local", approval_callback=lambda *a, **k: "deny")
    assert calls == []


@pytest.mark.parametrize("classes", [
    ["osascript.risky"],
    ["osascript.invisible"],
    ["osascript.literal_wrapped", "osascript.risky"],
    ["nonsense"],
])
def test_an_unsupported_id_voids_the_whole_list(smart_mode, classes):
    calls = smart_mode(classes)
    prompts = []

    def human(command, description, **kwargs):
        prompts.append(kwargs)
        return "deny"

    result = check_all_command_guards(ssh(BENIGN), "local", approval_callback=human)
    assert calls == [], "a list naming anything the gate refuses must not enable the class"
    assert len(prompts) == 1 and result["approved"] is False
