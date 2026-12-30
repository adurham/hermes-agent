"""A lost local turn from a client with no lost-turn controls (Hermes Mobile, a raw WS/HTTP submit)
settles like a messaging chat turn; a Desktop/TUI turn (cli_turn_v1) keeps the pause, and a bare
``/discard`` typed in a local chat resolves it instead of becoming a model prompt.

The Hermes Mobile app submits through the local API path with no Retry/Discard control and no
resolve-unknown endpoint: before this, one lost turn left its chat queued forever after every
gateway crash (the pause notice told the phone to send ``/discard``, which it could not do).
"""
import logging

import pytest

from gateway.config import Platform
from gateway.session import SessionSource
from gateway.session_authority import LiveSession, initialize_session_authority
from gateway.session_contract import SessionRef, Submission
from gateway.session_controls import AuthorityConnection
from tests.fixtures.storage_read import transcript_rows
from tests.fixtures.storage_seed import seed_messages, seed_session
from tests.gateway.test_prompt_queued_controls import _call
from tests.gateway.test_unknown_automation_settles import Peer, _runner
from tests.waiting import async_wait_until

MOBILE_CLIENT = {'kind': 'mobile', 'name': 'hermes-mobile-ios', 'version': '1.0.1'}  # committed as surface_v1.client


async def _lost_then_restart(tmp_path, monkeypatch, executed, payload):
    """Owner 1 admits *payload* as the head and a follower, claims the head, dies. Owner 2 starts."""
    store, runner = _runner(tmp_path, monkeypatch, executed)
    db = store.persistence
    # The settlement rule reads the submission payload, not the platform: the harness runs on a
    # messaging-source session because a real LOCAL session needs a frozen launch policy to drain.
    source = SessionSource(platform=Platform.TELEGRAM, chat_id='gw10')
    seed_session(db, 's', 'telegram')
    first = await initialize_session_authority(runner, profile_id='p', instance_id='owner-1')
    first.sessions['s'] = LiveSession(source, 's')
    ref = SessionRef('p', 's')
    actor = AuthorityConnection(first, Peer(), {'user_id': 'human'}).actor
    first._schedule = lambda ref: None
    head = await first.submit(actor, Submission('head', ref, payload, 'queue'))
    follower = await first.submit(actor, Submission('follower', ref, {'text': 'FOLLOWER'}, 'queue'))
    claimed = db.admissions.claim(epoch=first.epoch, session_id='s')
    assert claimed.admission_id == head.admission_id
    seed_messages(db, 's', {'role': 'user', 'content': 'HEAD'})
    second = await initialize_session_authority(runner, profile_id='p', instance_id='owner-2')
    second.sessions['s'] = LiveSession(source, 's')
    return store, second, head.admission_id, follower.admission_id


def _statuses(store):
    return {r.admission_id: (r.status, r.outcome)
            for r in store.admissions.list(session_id='s', pending_only=False)}


@pytest.mark.asyncio
async def test_a_lost_mobile_turn_settles_on_the_next_message_and_its_queue_runs(tmp_path, monkeypatch, caplog):
    """The Hermes Mobile turn (surface_v1, no cli_turn_v1) is fenced unknown across the restart and
    has no controls: the next submit settles it interrupted, the transcript carries the notice, and
    the queued follower + the new message run."""
    executed = []
    with caplog.at_level(logging.WARNING):
        store, authority, head_id, follower_id = await _lost_then_restart(
            tmp_path, monkeypatch, executed, {'text': 'HEAD', 'client': MOBILE_CLIENT})
    try:
        # No barrier to warn about at boot: this lost turn settles on its own.
        assert 'unknown_execution' not in caplog.text
        conn = AuthorityConnection(authority, Peer(), {'user_id': 'human'})
        conn.subscriptions['s'] = 'attached'
        reply = await _call(conn, 'prompt.submit', text='NEXT', submission_id='n1')
        assert reply['result']['status'] == 'queued', reply
        await async_wait_until(lambda: executed == ['FOLLOWER', 'NEXT']
                               and _statuses(authority.persistence).get(follower_id)[0] == 'terminal',
                               what='queue drained')
        statuses = _statuses(authority.persistence)
        assert statuses[head_id] == ('terminal', 'interrupted')
        assert statuses[follower_id] == ('terminal', 'completed')
        notices = [m['content'] for m in transcript_rows(authority.persistence, 's')
                   if m.get('display_kind') == 'failed_turn']
        assert notices and all('not be run again' in n for n in notices), notices
        # The lost input was never replayed and no `/discard` warning was needed.
        assert 'HEAD' not in executed
    finally:
        store.close_all_db_handles()


@pytest.mark.asyncio
async def test_a_lost_desktop_turn_keeps_the_pause_until_resolved(tmp_path, monkeypatch, caplog):
    """Desktop/TUI submits carry cli_turn_v1 (clarify_batch ...): they keep the pause, where
    Retry/Discard live beside the lost turn."""
    executed = []
    with caplog.at_level(logging.WARNING):
        store, authority, head_id, follower_id = await _lost_then_restart(
            tmp_path, monkeypatch, executed, {'text': 'HEAD', 'clarify_batch': True})
    try:
        warnings = [r.getMessage() for r in caplog.records if 'unknown_execution' in r.getMessage()]
        assert warnings and '/discard' in warnings[0], caplog.text
        authority._schedule(SessionRef('p', 's'))
        live = authority.sessions['s']
        await async_wait_until(lambda: live.task is not None and live.task.done(), what='drain paused')
        assert executed == []
        assert _statuses(authority.persistence)[head_id] == ('unknown', None)
        assert _statuses(authority.persistence)[follower_id] == ('queued', None)
    finally:
        store.close_all_db_handles()


@pytest.mark.asyncio
async def test_a_typed_discard_in_a_local_chat_resolves_the_lost_turn_and_is_never_admitted(tmp_path, monkeypatch):
    """A bare ``/discard`` submitted as a prompt (the phone has no command palette) resolves the
    session's lost turn through the fenced resolve_unknown, lands the transcript notice, returns the
    resolved receipt, and never enters the FIFO as a model prompt."""
    executed = []
    store, authority, head_id, follower_id = await _lost_then_restart(
        tmp_path, monkeypatch, executed, {'text': 'HEAD', 'clarify_batch': True})
    try:
        conn = AuthorityConnection(authority, Peer(), {'user_id': 'human'})
        conn.subscriptions['s'] = 'attached'
        reply = await _call(conn, 'prompt.submit', text='/discard', submission_id='d1')
        receipt = reply['result']
        assert (receipt['status'], receipt['outcome']) == ('terminal', 'interrupted'), reply
        await async_wait_until(lambda: executed == ['FOLLOWER']
                               and _statuses(authority.persistence).get(follower_id)[0] == 'terminal',
                               what='follower ran after discard')
        statuses = _statuses(authority.persistence)
        assert statuses[head_id] == ('terminal', 'interrupted')
        assert statuses[follower_id] == ('terminal', 'completed')
        rows = authority.persistence.admissions.list(session_id='s', pending_only=False)
        assert 'd1' not in {r.request_id for r in rows}, 'the typed /discard must never be admitted'
        notices = [m['content'] for m in transcript_rows(authority.persistence, 's')
                   if m.get('display_kind') == 'failed_turn']
        assert notices and all('not be run again' in n for n in notices), notices
    finally:
        store.close_all_db_handles()


@pytest.mark.asyncio
async def test_a_typed_discard_with_nothing_to_discard_is_refused_and_admits_nothing(tmp_path, monkeypatch):
    executed = []
    store, runner = _runner(tmp_path, monkeypatch, executed)
    db = store.persistence
    seed_session(db, 's', 'local')
    authority = await initialize_session_authority(runner, profile_id='p', instance_id='owner-1')
    authority.sessions['s'] = LiveSession(SessionSource(platform=Platform.TELEGRAM, chat_id='gw10'), 's')
    authority._schedule = lambda ref: None
    try:
        conn = AuthorityConnection(authority, Peer(), {'user_id': 'human'})
        conn.subscriptions['s'] = 'attached'
        reply = await _call(conn, 'prompt.submit', text='/discard', submission_id='d1')
        assert reply['error']['data']['reason'] == 'invalid_params', reply
        assert authority.persistence.admissions.list(session_id='s', pending_only=False) == []
    finally:
        store.close_all_db_handles()

@pytest.mark.asyncio
async def test_slash_exec_discard_resolves_the_lost_turn_for_a_local_session(tmp_path, monkeypatch):
    """Desktop/TUI type ``/discard`` as a slash command: ``slash.exec`` runs the local discard
    branch (the messaging handler keys on a chat route a local session does not have)."""
    from gateway import session_local
    executed = []
    store, authority, head_id, follower_id = await _lost_then_restart(
        tmp_path, monkeypatch, executed, {'text': 'HEAD', 'clarify_batch': True})
    try:
        # The harness session's source stands in for a local one: authorization is the local
        # adapter's job and is covered by the local-session suites.
        monkeypatch.setattr(session_local, 'authorize_local_source', lambda runner, source: True)
        conn = AuthorityConnection(authority, Peer(), {'user_id': 'human'})
        conn.subscriptions['s'] = 'attached'
        reply = await _call(conn, 'slash.exec', command='/discard')
        assert reply.get('result', {}).get('type') == 'exec', reply
        await async_wait_until(lambda: executed == ['FOLLOWER']
                               and _statuses(authority.persistence).get(follower_id)[0] == 'terminal',
                               what='follower ran after slash.exec /discard')
        assert _statuses(authority.persistence)[head_id] == ('terminal', 'interrupted')
    finally:
        store.close_all_db_handles()