"""``_turn_contract_nudge`` is ephemeral scaffolding: the end_turn contract's rejected prose draft
and its nudge row must never be written to the transcript or replayed as user context."""
from session_rules.turns import _is_ephemeral_scaffolding


def test_the_turn_contract_nudge_is_ephemeral_scaffolding():
    assert _is_ephemeral_scaffolding({'_turn_contract_nudge': True})


def test_existing_scaffolding_flags_still_read_as_ephemeral():
    for flag in ('_dropped_toolcall_nudge', '_kanban_stop_synthetic', '_empty_recovery_synthetic',
                 '_verification_stop_synthetic'):
        assert _is_ephemeral_scaffolding({flag: True}), flag


def test_an_ordinary_user_row_is_not_scaffolding():
    assert not _is_ephemeral_scaffolding({'role': 'user', 'content': 'hello'})
