"""Config defaults for the end_turn turn-close contract.

The enforcing readers (agent/end_turn.py, the conversation loop, system prompt) are ported by
the S1 agent-core slice. These keys must be seeded by DEFAULT_CONFIG here so a fresh profile has
them and ``hermes config`` can show them; the contract stays off until the owner turns it on.
"""

from __future__ import annotations

from hermes_cli.config_defaults import DEFAULT_CONFIG


def test_agent_block_carries_the_turn_contract_defaults():
    agent = DEFAULT_CONFIG["agent"]
    assert agent["turn_contract"] is False
    assert agent["turn_continuations"] == 20


def test_turn_continuations_is_a_non_negative_int():
    value = DEFAULT_CONFIG["agent"]["turn_continuations"]
    assert isinstance(value, int) and value >= 0
