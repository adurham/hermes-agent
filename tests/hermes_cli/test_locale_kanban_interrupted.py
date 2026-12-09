"""The English kanban ``interrupted`` ping text.

The kanban owner-interrupt recovery emits an ``interrupted`` task event when a restart/drain/Stop
supersedes an attempt; the notifier renders this key. Carried with that event kind (kanban/gateway
slices) so the notifier never shows a raw key for a live event.
"""

from __future__ import annotations

from agent.i18n import t


def test_interrupted_ping_names_the_supersede_and_stays_queued():
    text = t("gateway.kanban.ping.interrupted", head="Kanban t_abc")
    assert "Kanban t_abc" in text
    assert "SUPERSEDED" in text
    assert "stays queued" in text
    assert "{" not in text
