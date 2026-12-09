"""The gateway's failed-turn boundary names a Stop as a stop, not as an unprocessed request.

Before this, the gateway writer inlined its own two-way choice (partial vs failed), so a turn the
owner interrupted with Stop read "Your request was not processed" — false, the request was
accepted and the model may have been answering it (17 such rows in the three weeks before the
fix, against the owner's complaint "it is refusing to answer me"). The writer now delegates to
``agent.turn_failure_copy.failed_turn_notice`` with the interrupt facts from the agent result;
that family (and the core closer's matching call) is S1's half of the package, so this test pins
the gateway's forwarding with the family's contract stubbed.
"""
from types import SimpleNamespace

from gateway.run_turn_persistence import GatewayTurnPersistenceMixin


def test_the_gateway_writer_forwards_the_interrupt_facts(monkeypatch):
    from agent import turn_failure_copy

    seen = {}

    def failed_turn_notice(turn_messages, *, interrupted=False, turn_exit_reason=None, interrupt_reason=None):
        seen.update(turn_messages=list(turn_messages), interrupted=interrupted,
                    turn_exit_reason=turn_exit_reason, interrupt_reason=interrupt_reason)
        return 'stop copy'

    monkeypatch.setattr(turn_failure_copy, 'failed_turn_notice', failed_turn_notice)
    result = {
        'messages': [{'role': 'user', 'content': 'do it'},
                     {'role': 'tool', 'content': 'ran'}],
        'history_offset': 0,
        'interrupted': True,
        'turn_exit_reason': 'interrupted_by_user',
        'interrupt_reason': 'user_stop',
    }
    notice = GatewayTurnPersistenceMixin._hmwa_failed_turn_notice(SimpleNamespace(), result)

    assert notice == 'stop copy'
    assert seen['interrupted'] is True
    assert seen['turn_exit_reason'] == 'interrupted_by_user'
    assert seen['interrupt_reason'] == 'user_stop'
    assert any(row.get('role') == 'tool' for row in seen['turn_messages'])


def test_a_failed_turn_without_the_family_keeps_the_two_way_choice(monkeypatch):
    """Degradation path: until S1's family lands, the writer answers v1.0.0's own copy."""
    from agent import turn_failure_copy

    def failed_turn_notice(turn_messages):
        return 'legacy copy'

    monkeypatch.setattr(turn_failure_copy, 'failed_turn_notice', failed_turn_notice)
    base = {'history_offset': 0, 'interrupted': True}

    plain = GatewayTurnPersistenceMixin._hmwa_failed_turn_notice(
        SimpleNamespace(), {**base, 'messages': [{'role': 'user', 'content': 'hi'}]})
    partial = GatewayTurnPersistenceMixin._hmwa_failed_turn_notice(
        SimpleNamespace(), {**base, 'messages': [{'role': 'user', 'content': 'hi'},
                                                 {'role': 'tool', 'content': 'ran'}]})
    from agent.turn_failure_copy import FAILED_TURN_NOTICE, PARTIAL_FAILED_TURN_NOTICE
    assert plain == FAILED_TURN_NOTICE
    assert partial == PARTIAL_FAILED_TURN_NOTICE
