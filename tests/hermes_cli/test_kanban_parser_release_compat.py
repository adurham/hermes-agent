"""The kanban parser must not lean on a dispatcher import a release can drop.

A fork-only ``kbd.INFRA_REOPEN_PER_TICK`` default in ``kanban_parser.py`` merged cleanly with an upstream
release that removed this module's ``kanban_db_dispatch`` import (it moved the parser to
``kanban_constants``), and the merged tree then died at import with ``NameError`` — taking the whole
kanban CLI with it while the contract gate stayed green. Only the full-suite regression check saw it.
The fork-only ``reclassify-silent-bursts --limit`` default therefore stays out of the parser; ``kanban_ops``
supplies the dispatcher's cap when it is unset.
"""

from __future__ import annotations

import argparse

from hermes_cli import kanban as kc


def _parse(*argv: str) -> argparse.Namespace:
    parser = kc.build_parser(argparse.ArgumentParser().add_subparsers(dest="_top"))
    return parser.parse_args(list(argv))


def test_reclassify_limit_defaults_to_unset_so_the_dispatcher_cap_applies() -> None:
    assert _parse("reclassify-silent-bursts").limit is None
    assert _parse("reclassify-silent-bursts", "--limit", "7").limit == 7

