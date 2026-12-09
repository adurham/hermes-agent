"""Config default for fallback.on_policy_refusal.

A safety refusal is not an outage: with the key false the turn stays on the primary model,
surfaces the refusal (after a history-scrub rung) and arms no cooldown. The readers
(agent/error_classifier.try_activate_fallback and agent/turn_truncation) are ported by S1.
"""

from __future__ import annotations

from hermes_cli.config_defaults import DEFAULT_CONFIG


def test_fallback_policy_refusal_defaults_off():
    assert DEFAULT_CONFIG["fallback"]["on_policy_refusal"] is False
