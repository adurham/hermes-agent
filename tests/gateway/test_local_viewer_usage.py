"""``session.usage`` / ``session.stats``: the session-cumulative counters main's HermesCLI read off its
in-process agent (status bar, /usage, exit summary), published from the gateway (wave A2, CALLMAP W3)."""
from __future__ import annotations

from collections import deque
from types import SimpleNamespace

import pytest

from gateway.config import Platform

FIELDS = {'input_tokens', 'output_tokens', 'cache_read_tokens', 'cache_write_tokens', 'prompt_tokens',
          'completion_tokens', 'total_tokens', 'reasoning_tokens', 'api_calls', 'last_prompt_tokens',
          'context_tokens', 'context_length', 'config_context_length', 'context_source', 'compression_count',
          'avg_latency_s', 'tokens_per_s', 'last_turn_tokens', 'rate_limit', 'active_subagents', 'model',
          'provider', 'fallback_model'}


def _agent():
    compressor = SimpleNamespace(last_prompt_tokens=900, context_length=128000, _config_context_length=128000,
                                 compression_count=1)
    return SimpleNamespace(
        model='fake-model', provider='custom', session_id='sid',
        session_input_tokens=100, session_output_tokens=40, session_cache_read_tokens=10,
        session_cache_write_tokens=5, session_prompt_tokens=115, session_completion_tokens=40,
        session_total_tokens=155, session_reasoning_tokens=3, session_api_calls=2,
        context_compressor=compressor, _api_latency_history=deque([1.0, 3.0]),
        _api_output_history=deque([10, 30]), get_rate_limit_state=lambda: None,
        _session_messages=[], _turn_base_usage_anchor=None)


def test_usage_stats_is_exactly_the_frozen_field_list():
    from gateway.session_usage import usage_stats
    stats = usage_stats(_agent())
    assert set(stats) == FIELDS
    assert stats['input_tokens'] == 100 and stats['api_calls'] == 2 and stats['total_tokens'] == 155
    assert stats['avg_latency_s'] == 2.0 and stats['tokens_per_s'] == 10.0
    assert stats['context_length'] == 128000 and stats['compression_count'] == 1
    assert stats['rate_limit'] is None and stats['fallback_model'] is None
    from tui_gateway.contracts.registry import EVENTS
    EVENTS['session.usage'].payload.model_validate(stats)


def _turn(platform, published, agent):
    from gateway.run_turn_runner import TurnRunner
    turn = object.__new__(TurnRunner)
    turn._ctx = SimpleNamespace(source=SimpleNamespace(platform=platform, chat_id='chat'), _step_callback_sync=None,
                                _run_still_current=lambda: True, agent_holder=[agent],
                                _hooks_ref=SimpleNamespace(loaded_hooks=[]))
    turn._runner = SimpleNamespace()
    turn._approval_owner = (SimpleNamespace(sessions={'s': SimpleNamespace()}), 's', 1)
    turn._publish_execution = lambda kind, payload: published.append((kind, payload)) or True
    return turn


@pytest.mark.parametrize('platform', [Platform.LOCAL, Platform.TELEGRAM])
def test_each_api_step_publishes_usage_only_for_local_viewers(platform):
    published = []
    turn = _turn(platform, published, _agent())
    turn._step_callback_sync(2, [])
    kinds = [kind for kind, _ in published]
    if platform == Platform.LOCAL:
        from gateway.session_usage import usage_stats
        from tui_gateway.contracts.registry import EVENTS
        frame = next(payload for kind, payload in published if kind == 'session.usage')
        # One frame, both views: the loose counters the classic CLI / TUI mirror reads, and the TUI
        # view the Desktop status bar reads (without it its meters sit at the empty placeholder).
        assert {key: value for key, value in frame.items() if key != 'usage'} == usage_stats(_agent())
        assert frame['api_calls'] == 2
        assert frame['usage']['calls'] == 2 and frame['usage']['avg_tps'] == 10.0
        EVENTS['session.usage'].payload.model_validate(frame)
    else:
        assert 'session.usage' not in kinds


@pytest.mark.asyncio
async def test_session_stats_returns_the_same_dict(tmp_path, monkeypatch):
    from gateway.session_controls import AuthorityConnection
    from tests.gateway.test_surface_admission import _authority
    from tui_gateway.contracts.registry import CANONICAL_METHODS

    async def answer(event):
        return 'ok'
    authority = await _authority(tmp_path, monkeypatch, answer)
    agent = _agent()
    authority.runner._cached_agent_for = lambda route: agent
    connection = AuthorityConnection(authority, object(), {'user_id': 'owner'})
    try:
        await connection.dispatch({'id': 1, 'method': 'session.resume', 'params': {'session_id': 's'}})
        reply = await connection.dispatch({'id': 2, 'method': 'session.stats', 'params': {'session_id': 's'}})
        assert 'result' in reply, reply
        from gateway.session_usage import usage_stats
        assert reply['result'] == usage_stats(agent)
        CANONICAL_METHODS['session.stats'].result.model_validate(reply['result'])
    finally:
        await connection.close()


def test_completion_carries_main_tui_usage_from_the_turn_end_stats():
    """``message.complete.usage`` on a local-viewer turn is main's TUI ``Usage`` (``_get_usage``):
    context used/max/percent, ◷ latency, t/s, compressions — what the status bar paints."""
    from gateway.session_settlement_recovery import completion_payload
    from gateway.session_usage import usage_stats
    from tui_gateway.contracts.registry import EVENTS
    row = {'admission_id': 'a1', 'request_id': 'r1'}
    captured = {'result': {'final_response': 'hi'}, 'session_usage': usage_stats(_agent())}
    complete = completion_payload(row, {'outcome': 'completed'}, 'hi', captured)
    usage = complete['usage']
    assert usage['context_used'] == 900 and usage['context_max'] == 128000 and usage['context_percent'] == 1
    assert usage['avg_latency_s'] == 2.0 and usage['avg_tps'] == 10.0 and usage['compressions'] == 1
    assert (usage['input'], usage['output'], usage['total'], usage['calls']) == (100, 40, 155, 2)
    assert usage['cache_hit_pct'] == 9 and usage['model'] == 'fake-model'
    EVENTS['message.complete'].payload.model_validate({'text': 'hi', 'usage': usage})
    # No turn-end stats (messaging turns, recovered results): no usage key, as before.
    assert 'usage' not in completion_payload(row, {'outcome': 'completed'}, 'hi', {'result': {}})


def test_local_viewer_turn_end_records_stats_for_the_completion():
    from gateway.session_results import execution_result
    from gateway.session_usage import publish_usage
    published = []
    turn = _turn(Platform.LOCAL, published, _agent())
    captured = {}
    token = execution_result.set(captured)
    try:
        publish_usage(turn, _agent(), record=True)
    finally:
        execution_result.reset(token)
    frame = published[-1][1]
    # The captured stats stay the loose counters (``completion_payload`` maps them with
    # ``tui_usage`` for ``message.complete``); only the published frame carries both views.
    assert captured['session_usage'] == {key: value for key, value in frame.items() if key != 'usage'}
    assert 'usage' in frame


def test_usage_frame_carries_the_tui_view_the_desktop_status_bar_reads():
    """The Desktop status bar reads only ``payload.usage`` (``lib/statusbar.tsx``): a frame carrying
    the session-cumulative counters alone leaves its context / cache-hit / tokens-per-second meters
    at the empty placeholder for the whole turn, because the embedded backend's tick
    (``server._start_usage_ticker``) is the only producer of the nested view."""
    from gateway.session_usage import usage_frame, usage_stats
    from tui_gateway.contracts.registry import EVENTS
    frame = usage_frame(usage_stats(_agent()))
    EVENTS['session.usage'].payload.model_validate(frame)
    # The classic CLI / TUI mirror (``hermes_cli.gateway_agent.apply_session_usage``) reads these.
    assert frame['tokens_per_s'] == 10.0 and frame['context_length'] == 128000
    # The Desktop status bar reads these: context bar, cache-hit rate, throughput.
    usage = frame['usage']
    assert usage['context_used'] == 900 and usage['context_max'] == 128000 and usage['context_percent'] == 1
    assert usage['avg_tps'] == 10.0 and usage['cache_hit_pct'] == 9 and usage['compressions'] == 1


def _parity_agents():
    yield pytest.param(_agent(), id='steady')
    # A compressor that does not know its window yet: the ticker still reports its compactions.
    unsized = _agent()
    unsized.context_compressor.context_length = 0
    yield pytest.param(unsized, id='unsized-compressor')
    # Nothing measured yet: no context, cache, latency or throughput figures, never zeros.
    yield pytest.param(SimpleNamespace(model='fake-model', session_api_calls=0, context_compressor=None,
                                       get_rate_limit_state=lambda: None), id='fresh')


@pytest.mark.parametrize('agent', list(_parity_agents()))
def test_published_usage_view_matches_the_embedded_ticker(agent):
    """An older Desktop bundle reads only ``payload.usage`` off ``session.usage``, as the embedded
    backend's ticker sends it (``{'usage': server._get_usage(agent)}``). The gateway frame's nested
    view is that same object, computed from the same agent."""
    from gateway.session_usage import publish_usage
    from tui_gateway.server import _get_usage
    published = []
    publish_usage(_turn(Platform.LOCAL, published, agent), agent)
    kind, frame = published[-1]
    assert kind == 'session.usage'
    assert frame['usage'] == _get_usage(agent)


def test_a_window_plans_gauge_rides_the_canonical_usage_feed():
    """The Desktop status bar's plan allowance reads ``usage.plan_gauge``; a normal local session's
    ticks and turn-end usage come from the gateway (``usage_frame`` / ``tui_usage``), not ``_get_usage``."""
    from agent.credits_tracker import CreditsState
    from agent.usage_gauges import WindowGauge
    from gateway.session_usage import publish_usage, tui_usage, usage_stats
    from tui_gateway.contracts.registry import CANONICAL_METHODS, EVENTS
    from tui_gateway.server import _get_usage

    day = WindowGauge(id='day', scope='all', label='today', used_bp=4_200, resets_at_ms=4_000_000_000_000)
    agent = _agent()
    agent.provider = 'nous'  # the plan's owner; a gauge observed on another route is not this session's
    agent._credits_state = CreditsState(denominator_kind='usage_window', gauges=(day,))
    published = []
    publish_usage(_turn(Platform.LOCAL, published, agent), agent)
    frame = published[-1][1]
    expected = {'id': 'day', 'label': 'today', 'used_bp': 4_200, 'resets_at_ms': 4_000_000_000_000,
                'provider': 'nous'}
    assert frame['usage']['plan_gauge'] == expected == _get_usage(agent)['plan_gauge']
    assert tui_usage(usage_stats(agent))['plan_gauge'] == expected  # message.complete.usage
    EVENTS['session.usage'].payload.model_validate(frame)
    CANONICAL_METHODS['session.stats'].result.model_validate(usage_stats(agent))


def test_turn_end_publishes_the_agents_banner_info():
    """Main re-emitted ``session.info`` at every turn end; the first turn's carries the built agent's
    ``system_prompt`` (the banner's ``▸ System Prompt — N chars`` row, FINDINGS row 2) and tools."""
    from gateway.session_local_inventory import publish_settled_info
    published = []
    agent = _agent()
    agent._cached_system_prompt = 'You are Hermes.' * 10
    agent.tools = [{'function': {'name': 'terminal'}}]
    turn = _turn(Platform.LOCAL, published, agent)
    turn._approval_owner = (SimpleNamespace(profile_id='p'), 's', 1)
    from gateway import session_local
    original = session_local.local_session_info
    session_local.local_session_info = lambda authority, ref: {'model': 'fake-model', 'lazy': False}
    try:
        publish_settled_info(turn, agent)
    finally:
        session_local.local_session_info = original
    kind, info = published[-1]
    assert kind == 'session.info'
    assert info['system_prompt'] == agent._cached_system_prompt
    assert info['tools'] == {'terminal': ['terminal']} and info['context_length'] == 128000
    assert info['model'] == 'fake-model'


@pytest.mark.asyncio
async def test_local_viewer_admission_settles_with_tui_usage_on_message_complete(tmp_path, monkeypatch):
    """End-to-end through ``session_ingress``: ``publish_usage(record=True)`` writes ``captured['session_usage']`` during the turn, and the admission packing carries it into ``pending_results`` so ``completion_payload`` attaches ``usage`` to ``message.complete``."""
    from gateway.session_controls import AuthorityConnection
    from gateway.session_usage import publish_usage
    from tests.gateway.test_surface_admission import _authority

    published = []
    agent = _agent()

    async def answer(event):
        turn = _turn(Platform.LOCAL, published, agent)
        publish_usage(turn, agent, record=True)
        return 'done'

    authority = await _authority(tmp_path, monkeypatch, answer)
    frames = []
    authority.sessions['s'].event_stream.observers.add(frames.append)
    connection = AuthorityConnection(authority, object(), {'user_id': 'owner'})
    try:
        await connection.dispatch({'id': 1, 'method': 'session.resume', 'params': {'session_id': 's'}})
        reply = await connection.dispatch({'id': 2, 'method': 'prompt.submit', 'params': {
            'session_id': 's', 'submission_id': 'sub-1', 'text': 'hello'}})
        assert reply['result']['status'] == 'queued', reply
        await authority.sessions['s'].task
    finally:
        await connection.close()

    complete = next(f['params']['payload'] for f in frames if f['params']['type'] == 'message.complete')
    usage = complete.get('usage')
    assert isinstance(usage, dict), complete
    assert usage['cache_hit_pct'] == 9 and usage['avg_tps'] == 10.0
    assert usage['context_used'] == 900 and usage['context_max'] == 128000 and usage['context_percent'] == 1


def test_a_fallback_off_a_spent_nous_plan_still_shows_the_allowance(monkeypatch):
    """The turn a usage preflight moved onto the fallback never sees a Nous reply, so there are no
    ``x-nous-credits-*`` headers to read. The account's Portal block stands in — otherwise the
    readout vanished at 100%, the one moment it matters."""
    import time

    from hermes_cli import nous_account

    from gateway.session_usage import plan_gauge

    import time

    resets_at_ms = int(time.time() * 1000) + 7 * 3_600_000  # inside the 366-day plausibility window
    window = {'gauges': [{'id': 'day', 'scope': 'all', 'label': 'today', 'used_bp': 10_000,
                          'resets_at_ms': resets_at_ms}]}
    monkeypatch.setattr(nous_account, 'cached_nous_portal_account_info',
                        lambda **_kw: SimpleNamespace(usage_window=window))
    agent = _agent()
    agent._credits_state = None
    agent.provider = 'ollama-cloud'

    # A live fallback (the flag the preflight sets)...
    agent._fallback_activated = True
    agent._primary_runtime = {'provider': 'nous', 'model': 'deepseek/deepseek-v4.1-flash'}
    assert plan_gauge(agent) == {'id': 'day', 'label': 'today', 'used_bp': 10_000,
                                 'resets_at_ms': resets_at_ms, 'provider': 'nous'}

    # ...and after a restart the bound route is the backup itself (`_primary_runtime` moves with
    # it), so Nous is out of the mix until the operator switches back: a spent plan is not evidence
    # of a fallback, and a gauge for a plan this session no longer draws on would be a lie.
    agent._fallback_activated = False
    agent._primary_runtime = {'provider': 'ollama-cloud', 'model': 'deepseek-v4.1-flash'}
    assert plan_gauge(agent) is None

    # On the plan itself a plan header is still the gauge.
    agent.provider = 'nous'
    assert plan_gauge(agent) is None


def test_an_unspent_plan_on_another_provider_is_not_a_warning(monkeypatch):
    """Answering elsewhere with a healthy plan is a choice, not a fallback: stay quiet."""
    import time

    from hermes_cli import nous_account

    from gateway.session_usage import plan_gauge

    window = {'gauges': [{'id': 'day', 'scope': 'all', 'label': 'today', 'used_bp': 2_900,
                          'resets_at_ms': 4_000_000_000_000}]}
    monkeypatch.setattr(nous_account, 'cached_nous_portal_account_info',
                        lambda **_kw: SimpleNamespace(usage_window=window))
    agent = _agent()
    agent._credits_state = None
    agent.provider = 'ollama-cloud'
    agent._fallback_activated = False

    assert plan_gauge(agent) is None


def test_a_manual_switch_shows_the_new_providers_own_windows(monkeypatch):
    """The reported bug: a session started on Nous, the plan hit 100%, and the operator switched it
    to Claude by hand. ``switch_model`` moves ``_primary_runtime`` with the pick and clears the
    fallback flag, so nothing was left behind — the bar must show Claude's own windows (and name no
    swap), not the spent plan the session no longer draws on."""
    import time
    from datetime import UTC, datetime

    from agent import account_usage_cache
    from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow
    from hermes_cli import nous_account

    from gateway.session_usage import plan_gauge, plan_route, usage_stats

    resets = datetime.fromtimestamp(int(time.time()) + 3 * 86_400, tz=UTC)
    snapshot = AccountUsageSnapshot(
        provider='claude-subscription-directsdk-experimental', source='oauth_usage_api',
        fetched_at=datetime.now(UTC),
        windows=(AccountUsageWindow('Current session', 12.0, resets),
                 AccountUsageWindow('Current week', 42.0, resets),
                 AccountUsageWindow('Opus week', 91.0, resets, scope='model')))
    monkeypatch.setattr(account_usage_cache, 'cached_account_usage',
                        lambda provider, **_kw: snapshot if provider == 'claude-subscription-directsdk-experimental' else None)
    monkeypatch.setattr(account_usage_cache, 'snapshot_is_stale', lambda _snapshot: False)
    monkeypatch.setattr(nous_account, 'cached_nous_portal_account_info',
                        lambda **_kw: SimpleNamespace(usage_window={'gauges': [
                            {'id': 'week', 'scope': 'all', 'label': 'this week', 'used_bp': 10_000,
                             'resets_at_ms': int((time.time() + 86_400) * 1000)}]}))
    agent = _agent()
    agent.provider = 'claude-subscription-directsdk-experimental'
    agent.model = 'claude-opus-5-5'
    agent._credits_state = None
    agent._fallback_activated = False
    agent._primary_runtime = {'provider': 'claude-subscription-directsdk-experimental',
                              'model': 'claude-opus-5-5'}

    gauge = plan_gauge(agent)

    # The current-session window wins over the fuller weekly one; the model-scoped Opus week (91%)
    # cannot block the account.
    assert gauge == {'id': 'session', 'label': 'Current session', 'used_bp': 1_200,
                     'resets_at_ms': int(resets.timestamp() * 1000),
                     'provider': 'claude-subscription-directsdk-experimental'}
    assert plan_route(agent) is None
    stats = usage_stats(agent)
    assert stats['plan_gauge'] == gauge
    assert 'route' not in stats  # a deliberate pick is not a fallback


def test_a_fallback_keeps_the_primaries_allowance_and_names_it(monkeypatch):
    """A real fallback (the live flag) is the one case the bar explains as a swap: the allowance
    belongs to the chat's own route, even when that route is not Nous."""
    import time
    from datetime import UTC, datetime

    from agent import account_usage_cache
    from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

    from gateway.session_usage import plan_gauge, plan_route

    resets = datetime.fromtimestamp(int(time.time()) + 3 * 3_600, tz=UTC)
    snapshot = AccountUsageSnapshot(
        provider='claude-subscription-directsdk-experimental', source='oauth_usage_api',
        fetched_at=datetime.now(UTC),
        windows=(AccountUsageWindow('Current session', 100.0, resets),))
    monkeypatch.setattr(account_usage_cache, 'cached_account_usage',
                        lambda provider, **_kw: snapshot if provider == 'claude-subscription-directsdk-experimental' else None)
    monkeypatch.setattr(account_usage_cache, 'snapshot_is_stale', lambda _snapshot: False)
    agent = _agent()
    agent.provider = 'ollama-cloud'
    agent.model = 'deepseek-v4.1-flash'
    agent._credits_state = None
    agent._fallback_activated = True
    agent._primary_runtime = {'provider': 'claude-subscription-directsdk-experimental',
                              'model': 'claude-opus-5-5'}

    gauge = plan_gauge(agent)
    assert gauge is not None and gauge['provider'] == 'claude-subscription-directsdk-experimental'
    assert plan_route(agent) == {
        'model': 'deepseek-v4.1-flash', 'provider': 'ollama-cloud', 'fallback_active': True,
        'primary_model': 'claude-opus-5-5', 'primary_provider': 'claude-subscription-directsdk-experimental',
        'reason': None}


def test_the_route_names_why_the_swap_happened(monkeypatch):
    """A status bar that only knows "a fallback is active" must assume the allowance is spent and
    print its percentage and reset — which painted a safety refusal as an out-of-credits notice on
    a plan at 42%. The cause rides the payload so the bar can say what actually happened."""
    import time
    from datetime import UTC, datetime

    from agent import account_usage_cache
    from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

    from gateway.session_usage import plan_route

    resets = datetime.fromtimestamp(int(time.time()) + 2 * 3_600, tz=UTC)
    snapshot = AccountUsageSnapshot(
        provider='claude-subscription-directsdk-experimental', source='oauth_usage_api',
        fetched_at=datetime.now(UTC),
        windows=(AccountUsageWindow('Current session', 4200.0, resets),))
    monkeypatch.setattr(account_usage_cache, 'cached_account_usage',
                        lambda provider, **_kw: snapshot if provider == 'claude-subscription-directsdk-experimental' else None)
    monkeypatch.setattr(account_usage_cache, 'snapshot_is_stale', lambda _snapshot: False)
    agent = _agent()
    agent.provider = 'ollama-cloud'
    agent.model = 'deepseek-v4.1-flash'
    agent._credits_state = None
    agent._fallback_activated = True
    agent._primary_runtime = {'provider': 'claude-subscription-directsdk-experimental',
                              'model': 'claude-opus-5-5'}
    agent._provider_fallback_reason = 'content_policy_blocked'

    route = plan_route(agent)
    assert route is not None and route['reason'] == 'content_policy_blocked'
    # Cleared with the rest of the fallback state on a restore: a stale cause must not outlive
    # the swap it explains.
    agent._provider_fallback_reason = None
    assert (plan_route(agent) or {}).get('reason') is None


def test_usage_stats_names_the_route_a_fallback_carries(monkeypatch):
    """The status bar can only say "answering on X" if the payload names the chat's own route:
    the backup provider otherwise reads as the operator's choice."""
    import time

    from hermes_cli import nous_account

    from gateway.session_usage import usage_stats
    from tui_gateway.contracts.registry import CANONICAL_METHODS

    window = {'gauges': [{'id': 'day', 'scope': 'all', 'label': 'today', 'used_bp': 10_000,
                          'resets_at_ms': int(time.time() * 1000) + 3_600_000}]}
    monkeypatch.setattr(nous_account, 'cached_nous_portal_account_info',
                        lambda **_kw: SimpleNamespace(usage_window=window))
    agent = _agent()
    agent.provider = 'ollama-cloud'
    agent.model = 'deepseek-v4.1-flash'
    agent._credits_state = None
    agent._fallback_activated = True
    agent._primary_runtime = {'provider': 'nous', 'model': 'deepseek/deepseek-v4.1-flash'}
    # The plan is what the bar names, even though this reply carried no plan headers.
    agent._credits_state = SimpleNamespace(is_usage_window=False, gauges=())

    stats = usage_stats(agent)

    assert stats['route'] == {
        'model': 'deepseek-v4.1-flash', 'provider': 'ollama-cloud', 'fallback_active': True,
        'primary_model': 'deepseek/deepseek-v4.1-flash', 'primary_provider': 'nous', 'reason': None}
    CANONICAL_METHODS['session.stats'].result.model_validate(stats)

    # A fallback bound into the session (post-restart) has no live flag and its snapshot names the
    # backup: there is no departure left to report. The bar shows that route's own allowance (or
    # nothing) instead of claiming a swap away from Nous.
    agent._fallback_activated = False
    agent._primary_runtime = {'provider': 'ollama-cloud', 'model': 'deepseek-v4.1-flash'}
    assert 'route' not in usage_stats(agent)

    # On its own route: no swap to name, and the frozen field list stays exactly as it was.
    agent.provider = 'nous'
    assert 'route' not in usage_stats(agent)


def test_a_cold_process_warms_the_portal_snapshot_off_the_usage_tick(monkeypatch):
    """A session that started on the fallback never runs a usage preflight, which is the only thing
    that fills `nous_account`'s snapshot cache: the bar had no number and would never get one. The
    tick must not block on the Portal — it starts one background fetch and reads the result next
    time."""
    import threading
    import time

    from hermes_cli import nous_account

    from gateway import session_usage

    calls = []

    def fetch(**_kwargs):
        calls.append(_kwargs)
        # Stand in for the round trip and the cache write it performs.
        monkeypatch.setattr(nous_account, 'cached_nous_portal_account_info',
                            lambda **_kw: SimpleNamespace(usage_window={'gauges': []}))
        return SimpleNamespace(usage_window={'gauges': []})

    monkeypatch.setattr(nous_account, 'cached_nous_portal_account_info', lambda **_kw: None)
    monkeypatch.setattr(nous_account, 'get_nous_portal_account_info', fetch)
    monkeypatch.setattr(session_usage, '_portal_warm_at', 0.0)

    started = time.monotonic()
    assert session_usage._portal_window_gauges() == ()  # cold: nothing to show yet
    assert time.monotonic() - started < 1.0, 'the usage tick must not block on the Portal'

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not calls:
        time.sleep(0.02)
    for thread in threading.enumerate():
        if thread.name == 'portal-usage-warm':
            thread.join(timeout=5)

    assert calls and calls[0].get('force_fresh') is True, 'only a fresh call carries the window'
    # ...and the guard keeps a hot tick from starting another round trip.
    session_usage._portal_window_gauges()
    assert len(calls) == 1


def test_resume_snapshot_carries_the_resident_agents_own_readouts():
    """A viewer switching to a session paints that session's cache-hit / t/s from the resume snapshot: the
    live agent's once it has called the model, else the stored row's (no t/s: latency is not stored)."""
    from gateway.session_usage import snapshot_usage
    row = {'input_tokens': 150, 'output_tokens': 40, 'cache_read_tokens': 800, 'cache_write_tokens': 50,
           'api_call_count': 3, 'model': 'm'}
    record = SimpleNamespace(as_session_row=lambda: row)
    authority = SimpleNamespace(sessions={'s': SimpleNamespace(compression_count=0)}, persistence=SimpleNamespace(
        sessions=SimpleNamespace(get=lambda sid: record if sid == 's' else None)))
    ref = SimpleNamespace(session_id='s')
    usage = snapshot_usage(authority, ref, _agent())
    assert usage['cache_hit_pct'] == 9 and usage['avg_tps'] == 10.0 and usage['calls'] == 2
    for agent in (None, SimpleNamespace(model='m', session_api_calls=0)):  # restarted gateway / unused agent
        stored = snapshot_usage(authority, ref, agent)
        assert stored['cache_hit_pct'] == 80 and stored['calls'] == 3 and 'avg_tps' not in stored
    assert snapshot_usage(authority, SimpleNamespace(session_id='gone'), None) is None


def test_a_rolled_over_session_window_never_fabricates_a_zero_percent(monkeypatch):
    """Claude's 5-hour window resets several times a day, and until a fetch re-anchors it the cached
    snapshot still holds the window that just ended. That window must never be promoted to the week,
    and it must never be reported as a 0% either: a 0 with no reset is indistinguishable from a real
    empty window, and a status bar that caches it has no reset instant to expire it — on 2026-11-30
    the bar sat on `Current session 0%` while the account was 16% used, until the app restarted.
    No gauge keeps the bar on that window's last honest number instead."""
    from datetime import UTC, datetime, timedelta

    from agent import account_usage_cache
    from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow

    from gateway.session_usage import plan_gauge

    provider = 'claude-subscription-directsdk-experimental'
    now = datetime.now(UTC)
    snapshot = AccountUsageSnapshot(
        provider=provider, source='claude_code_get_usage', fetched_at=now,
        windows=(AccountUsageWindow('Current session', 42.0, now - timedelta(minutes=2)),
                 AccountUsageWindow('Current week', 12.0, now + timedelta(days=6))))
    refreshes = []
    monkeypatch.setattr(account_usage_cache, 'cached_account_usage',
                        lambda name, **_kw: snapshot if name == provider else None)
    monkeypatch.setattr(account_usage_cache, 'snapshot_is_stale', lambda _snapshot: False)
    monkeypatch.setattr(account_usage_cache, 'refresh_account_usage_async',
                        lambda providers: refreshes.append(list(providers)))
    agent = _agent()
    agent.provider = provider
    agent._credits_state = None
    agent._fallback_activated = False

    # Neither the rolled-over session window nor the weekly one: the bar keeps its last honest read.
    assert plan_gauge(agent) is None
    assert refreshes == [[provider]]

    # A full window still blocks the bar whatever the session window is doing.
    full = AccountUsageSnapshot(
        provider=provider, source='claude_code_get_usage', fetched_at=now,
        windows=(AccountUsageWindow('Current session', 42.0, now - timedelta(minutes=2)),
                 AccountUsageWindow('Current week', 100.0, now + timedelta(days=6))))
    monkeypatch.setattr(account_usage_cache, 'cached_account_usage',
                        lambda name, **_kw: full if name == provider else None)
    gauge = plan_gauge(agent)
    assert gauge is not None and gauge['id'] == 'week' and gauge['used_bp'] == 10_000


@pytest.mark.asyncio
async def test_a_keep_alive_between_turns_moves_every_viewers_cache_deadline(tmp_path, monkeypatch):
    """A keep-alive renews the cache with no turn running, when nothing else publishes: the session's own
    stream carries a usage frame with the renewed end, or the viewers' indicator goes cold at the old one."""
    import agent.prompt_cache_clock as clock
    from agent.prompt_cache_lifecycle.warmer import get_prompt_cache_warmer
    from agent.usage_pricing import normalize_usage
    from gateway.session_usage import idle_usage_publisher
    from tests.gateway.test_surface_admission import _authority
    from tui_gateway.contracts.registry import EVENTS

    async def answer(event):
        return 'ok'
    authority = await _authority(tmp_path, monkeypatch, answer)
    frames = []
    authority.sessions['s'].event_stream.observers.add(frames.append)
    agent = _agent()
    agent.__dict__.update(provider='anthropic', base_url='https://api.anthropic.com', model='claude-sonnet-4-6',
                          api_mode='anthropic_messages', session_id='s', _cache_ttl='5m', _use_prompt_caching=True,
                          _session_db=None)
    request = {'messages': [{'role': 'system', 'content': [
        {'type': 'text', 'text': 'sys', 'cache_control': {'type': 'ephemeral'}}]}]}
    monkeypatch.setattr(clock.time, 'time', lambda: 1_000.0)
    clock.record_attempt_sent(agent, request)
    clock.record_cache_response(agent, normalize_usage({'input_tokens': 5, 'output_tokens': 1,
                                                        'cache_read_input_tokens': 4096}, provider='anthropic',
                                                       api_mode='anthropic_messages'),
                                model=agent.model, provider=agent.provider, base_url=agent.base_url,
                                api_mode=agent.api_mode)
    agent.prompt_cache_callback = idle_usage_publisher((authority, 's', 1), agent)
    resident = {'agent': agent}
    monkeypatch.setattr(authority, 'agent', lambda ref: resident['agent'] if ref.session_id == 's' else None)

    get_prompt_cache_warmer(agent)._announce()  # what a keep-alive's folded reply does

    usage_frames = [f['params'] for f in frames if f['params']['type'] == 'session.usage']
    frame = usage_frames[0]
    assert frame['payload']['usage']['cache_warm_until'] == 1_300.0
    assert frame['payload']['prompt_cache_warm_until'] == 1_300.0
    EVENTS['session.usage'].payload.model_validate(frame['payload'])

    # /model or /new evicted it while its refresh was on the wire: the replaced agent's window is not the session's.
    resident['agent'] = _agent()
    get_prompt_cache_warmer(agent)._announce()
    assert [f['params'] for f in frames if f['params']['type'] == 'session.usage'] == usage_frames
