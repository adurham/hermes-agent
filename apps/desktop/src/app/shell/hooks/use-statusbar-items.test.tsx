import { act, renderHook } from '@testing-library/react'
import type { WritableAtom } from 'nanostores'
import { isValidElement, type ReactNode } from 'react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { group } from '@/components/pane-shell/tree/model'
import { $layoutTree, noteActiveTreeGroup } from '@/components/pane-shell/tree/store'
import { en } from '@/i18n/en'
import { createClientSessionState } from '@/lib/chat-runtime'
import type * as DesktopFs from '@/lib/desktop-fs'
import { usageContextLabel } from '@/lib/statusbar'
import { $freeTierStatus } from '@/store/free-tier'
import { INTERFACE_MODES, setInterfaceMode } from '@/store/interface-mode'
import { markOnboardingDecided, setOnboardingSurfaceActive } from '@/store/onboarding-presence'
import { resetPlanGauges } from '@/store/plan-gauge'
import {
  $connection,
  $currentCwd,
  $currentUsage,
  $selectedStoredSessionId,
  $sessions,
  $sessionStartedAt,
  $tileSessionFocusStartedAt,
  setActiveSessionId
} from '@/store/session'
import { $focusedTreePaneId as $focusedTreePaneIdMock } from '@/store/session-focus'
import { $sessionStates, $sessionTiles } from '@/store/session-states'
import { $statusbarVisible, setStatusbarItemVisible } from '@/store/statusbar-prefs'
import { $desktopVersion, $updateStatus } from '@/store/updates'
import type { ContextBreakdown, FreeTierStatus, UsageStats } from '@/types/hermes'

import { useStatusbarItems } from './use-statusbar-items'

// The mock above replaces the computed store with a writable atom.
const $focusedTreePaneId = $focusedTreePaneIdMock as unknown as WritableAtom<null | string>

const selectDesktopPaths = vi.hoisted(() => vi.fn<(options?: unknown) => Promise<string[]>>())

vi.mock('@/lib/desktop-fs', async importOriginal => ({
  ...(await importOriginal<typeof DesktopFs>()),
  selectDesktopPaths
}))

// The focused pane is derived from the layout tree; a settable atom stands in
// so a test can focus a tile without building a pane tree.
vi.mock('@/store/session-focus', async () => {
  const { atom, computed } = await import('nanostores')
  const { $selectedStoredSessionId } = await import('@/store/session')

  // The focused pane is derived from the layout tree; a settable atom stands
  // in so a test can focus a tile without building a pane tree.
  const $focusedTreePaneId = atom<null | string>(null)

  // The preview store (reached via session-states) derives $visiblePreviewTabs
  // from $focusedStoredSessionId at import time, and the timer tests depend on
  // the REAL derivation (tile focus overrides the primary selection), so the
  // mock mirrors session-focus's shape instead of stubbing a static atom.
  const TILE_PANE_PREFIX = 'session-tile:'

  return {
    isApprovalContentPane: (paneId?: string) =>
      paneId === 'workspace' ||
      Boolean(paneId?.startsWith(TILE_PANE_PREFIX) || paneId?.startsWith('plugin-workspace:')),
    TILE_PANE_PREFIX,
    $lastApprovalContentPane: $focusedTreePaneId,
    $focusedTreePaneId,
    $focusedSessionIsTile: computed($focusedTreePaneId, active => Boolean(active?.startsWith(TILE_PANE_PREFIX))),
    $focusedStoredSessionId: computed([$focusedTreePaneId, $selectedStoredSessionId], (active, selected) =>
      active?.startsWith(TILE_PANE_PREFIX) ? active.slice(TILE_PANE_PREFIX.length) : selected
    )
  }
})

// $focusedStoredSessionId derives from the LAYOUT TREE ($activeTreeGroup +
// $layoutTree), not from session-focus's pane atom: focusing a tile means the
// main zone's active pane IS that tile. Drive the tree the same way.
const MAIN_GROUP_ID = 'statusbar-test-main'

function focusPane(storedId: null | string): void {
  const tilePane = storedId ? `session-tile:${storedId}` : null

  $layoutTree.set(
    tilePane
      ? group(['workspace', tilePane], { active: tilePane, id: MAIN_GROUP_ID })
      : group(['workspace'], { active: 'workspace', id: MAIN_GROUP_ID })
  )
  noteActiveTreeGroup(MAIN_GROUP_ID)
  $focusedTreePaneId.set(tilePane)
}

const wrapper = ({ children }: { children: ReactNode }) => <MemoryRouter>{children}</MemoryRouter>

function renderStatusbarItems(changeSessionCwd: (cwd: string, sessionId?: string) => Promise<void> = async () => {}) {
  const { result } = renderHook(
    () =>
      useStatusbarItems({
        agentsOpen: false,
        changeSessionCwd,
        chatOpen: true,
        commandCenterOpen: false,
        extraLeftItems: [],
        extraRightItems: [],
        freshDraftReady: false,
        gatewayState: 'ready',
        inferenceStatus: null,
        openAgents: () => {},
        openCommandCenterSection: () => {},
        requestGateway: async () => undefined as never,
        statusSnapshot: null,
        toggleCommandCenter: () => {}
      }),
    { wrapper }
  )

  return result.current
}

function workspaceMenu(changeSessionCwd?: (cwd: string, sessionId?: string) => Promise<void>) {
  const workspace = renderStatusbarItems(changeSessionCwd).leftStatusbarItems.find(item => item.id === 'workspace-cwd')

  return (workspace?.menuItems ?? []).filter(item => !item.hidden)
}

function workspaceMenuIds(): string[] {
  return workspaceMenu().map(item => item.id)
}

afterEach(() => {
  $connection.set(null)
  $currentCwd.set('')
  $sessionTiles.set([])
  focusPane(null)
  $selectedStoredSessionId.set(null)
  $sessions.set([])
  $sessionStartedAt.set(null)
  $tileSessionFocusStartedAt.set(null)
  $desktopVersion.set(null)
  $updateStatus.set(null)
})

describe('statusbar update channel vocabulary', () => {
  it('names a stable release update without presenting its commit distance', () => {
    act(() => {
      $desktopVersion.set({
        appVersion: '0.21.6',
        electronVersion: '37',
        hermesRoot: '/h',
        nodeVersion: '22',
        platform: 'linux'
      })
      $updateStatus.set({
        behind: 4,
        channel: 'stable',
        latestTag: 'v0.21.7',
        supported: true,
        updateAvailable: true
      })
    })

    const version = renderStatusbarItems().statusbarItems.find(item => item.id === 'version-client')

    expect(version?.label).toBe('v0.21.6 (update)')
    expect(version?.title).toContain('v0.21.7 is available')
  })

  it('names a stable release older than the checkout as a rollback', () => {
    act(() => {
      $desktopVersion.set({
        appVersion: '0.21.7',
        electronVersion: '37',
        hermesRoot: '/h',
        nodeVersion: '22',
        platform: 'linux'
      })
      $updateStatus.set({
        behind: -1,
        channel: 'stable',
        rollback: true,
        sourceVersion: '0.21.7',
        supported: true,
        updateAvailable: true
      })
    })

    const version = renderStatusbarItems().statusbarItems.find(item => item.id === 'version-client')

    expect(version?.title).toContain(en.settings.about.channel.rollbackBody('v0.21.7'))
    expect(version?.title).not.toContain(en.shell.statusbar.update)
  })
})

describe('statusbar workspace menu — "Open containing folder"', () => {
  it('offers reveal for a local workspace and hides it when the connection is remote', () => {
    $currentCwd.set('/home/me/project')
    $connection.set({ mode: 'local' } as never)
    expect(workspaceMenuIds()).toContain('reveal-workspace-finder')

    $connection.set({ mode: 'remote' } as never)
    expect(workspaceMenuIds()).not.toContain('reveal-workspace-finder')
  })

  // The reporter's topology (#115167): the window's primary is local but the
  // focused tile is a Connections-tagged session on a remote gateway. The gate
  // follows the FOCUSED session's owner, not the window's primary.
  it('hides reveal for a focused remote tile inside a local-primary window', () => {
    $connection.set({ mode: 'local' } as never)
    $selectedStoredSessionId.set('primary-local')
    $sessionTiles.set([
      {
        ownerRoute: { connectionId: 'conn-remote', mode: 'remote', profile: 'default' },
        storedSessionId: 'tile-remote'
      }
    ])
    focusPane('tile-remote')
    // A focused tile never inherits the primary's cwd; its stored row carries it.
    $sessions.set([{ cwd: '/srv/bot/workspace', id: 'tile-remote' }] as never)

    expect(workspaceMenuIds()).toContain('copy-workspace-path')
    expect(workspaceMenuIds()).not.toContain('reveal-workspace-finder')
  })
})

describe('statusbar workspace menu — change working directory', () => {
  it('re-homes the primary chat through the picker', async () => {
    const changeSessionCwd = vi.fn(async () => {})
    selectDesktopPaths.mockResolvedValueOnce(['/opt/data/profiles/austin'])
    $currentCwd.set('/opt/data')

    const item = workspaceMenu(changeSessionCwd).find(menuItem => menuItem.id === 'change-workspace-path')
    item?.onSelect?.()

    await vi.waitFor(() => expect(changeSessionCwd).toHaveBeenCalledWith('/opt/data/profiles/austin', undefined))
    expect(selectDesktopPaths).toHaveBeenCalledWith(
      expect.objectContaining({ defaultPath: '/opt/data', directories: true })
    )
  })

  it("targets a focused tile's own runtime, and is absent for a cold tile or another gateway's tile", async () => {
    const changeSessionCwd = vi.fn(async () => {})
    selectDesktopPaths.mockResolvedValueOnce(['/srv/bot'])
    $selectedStoredSessionId.set('primary')
    $sessions.set([{ cwd: '/opt/data', id: 'tile' }] as never)
    $sessionTiles.set([
      { ownerRoute: { connectionId: null, mode: 'local', profile: 'austin' }, storedSessionId: 'tile' }
    ] as never)
    focusPane('tile')

    expect(workspaceMenuIds()).not.toContain('change-workspace-path')

    $sessionTiles.set([
      {
        ownerRoute: { connectionId: null, mode: 'local', profile: 'austin' },
        runtimeId: 'tile-rt',
        storedSessionId: 'tile'
      }
    ] as never)
    workspaceMenu(changeSessionCwd)
      .find(menuItem => menuItem.id === 'change-workspace-path')
      ?.onSelect?.()
    await vi.waitFor(() => expect(changeSessionCwd).toHaveBeenCalledWith('/srv/bot', 'tile-rt'))

    $sessions.set([{ connection_id: 'conn-remote', cwd: '/opt/data', id: 'tile' }] as never)
    expect(workspaceMenuIds()).not.toContain('change-workspace-path')
  })
})

const statusbarOptions = {
  agentsOpen: false,
  changeSessionCwd: async () => {},
  chatOpen: true,
  commandCenterOpen: false,
  extraLeftItems: [],
  extraRightItems: [],
  freshDraftReady: false,
  gatewayState: 'ready' as const,
  inferenceStatus: null,
  openAgents: () => {},
  openCommandCenterSection: () => {},
  requestGateway: async () => undefined as never,
  statusSnapshot: null,
  toggleCommandCenter: () => {}
}

function sessionTimerItem() {
  const { result } = renderHook(() => useStatusbarItems(statusbarOptions), { wrapper })

  return result.current.statusbarItems.find(item => item.id === 'session-timer')
}

function timerSince(item: ReturnType<typeof sessionTimerItem>): number | null {
  return isValidElement<{ since: number | null }>(item?.detail) ? item.detail.props.since : null
}

describe('statusbar session timer — focused since (#103123)', () => {
  const dayOldRowSeconds = 1_700_000_000

  it('uses the primary focus stamp, not the row age, and labels it so a long value is not a turn', () => {
    $selectedStoredSessionId.set('primary')
    $sessionStartedAt.set(4_000)
    $sessions.set([{ id: 'primary', started_at: dayOldRowSeconds }] as never)
    focusPane(null)

    const item = sessionTimerItem()

    expect(timerSince(item)).toBe(4_000)
    expect(item?.label).toBe('Focused for')
    expect(item?.title).toMatch(/not how long a turn/)
  })

  it('stamps tile focus instead of the day-old row, on the same labeled item', () => {
    const before = Date.now()

    $selectedStoredSessionId.set('primary')
    $sessionStartedAt.set(4_000)
    $sessions.set([{ id: 'tile-old', started_at: dayOldRowSeconds }] as never)
    focusPane('tile-old')

    const item = sessionTimerItem()
    const since = timerSince(item)

    expect(since).toBeGreaterThanOrEqual(before)
    expect(since).toBeLessThanOrEqual(Date.now())
    expect(since).not.toBe(dayOldRowSeconds * 1000)
    expect(since).not.toBe(4_000)
    expect(item?.label).toBe('Focused for')
    expect(item?.hidden).toBeFalsy()
  })

  it('re-stamps when the same tile is focused again after primary', () => {
    const now = vi.spyOn(Date, 'now')

    $selectedStoredSessionId.set('primary')
    now.mockReturnValue(10_000)
    focusPane('tile-old')
    expect($tileSessionFocusStartedAt.get()).toEqual({ since: 10_000, storedId: 'tile-old' })

    now.mockReturnValue(20_000)
    focusPane(null)
    expect($tileSessionFocusStartedAt.get()?.since).toBe(10_000)

    now.mockReturnValue(30_000)
    focusPane('tile-old')
    expect($tileSessionFocusStartedAt.get()).toEqual({ since: 30_000, storedId: 'tile-old' })

    now.mockRestore()
  })

  it('hides the item when a focused tile has no focus stamp', () => {
    $selectedStoredSessionId.set('primary')
    $sessionStartedAt.set(4_000)
    $sessions.set([{ id: 'tile-old', started_at: dayOldRowSeconds }] as never)
    focusPane('tile-old')
    $tileSessionFocusStartedAt.set(null)

    const item = sessionTimerItem()

    expect(timerSince(item)).toBeNull()
    expect(item?.hidden).toBe(true)
  })
})

describe('useStatusbarItems session timer — runtime cache anchor', () => {
  it("anchors a focused branch tile to its runtime cache instead of the parent's stored age", () => {
    const parentRowStartedAt = 1_600_000_000
    const branchRuntimeStartedAt = 1_800_000_000_000

    // The branch is a live runtime on the focused tile; its slice carries the
    // runtime's own start, which must win over the parent row's stored age.
    setActiveSessionId('branch-runtime')
    $selectedStoredSessionId.set('parent-stored')
    $sessionStartedAt.set(1_700_000_000_000)
    $sessions.set([
      { id: 'parent-stored', started_at: parentRowStartedAt },
      { id: 'branch-stored', parent_session_id: 'parent-stored', started_at: parentRowStartedAt }
    ] as never)
    $sessionTiles.set([
      {
        ownerRoute: { connectionId: null, mode: 'local', profile: 'default' },
        runtimeId: 'branch-runtime',
        storedSessionId: 'branch-stored'
      }
    ] as never)
    $sessionStates.set({
      'branch-runtime': { ...createClientSessionState('branch-stored'), runtimeStartedAt: branchRuntimeStartedAt }
    } as never)
    focusPane('branch-stored')

    const item = sessionTimerItem()
    const since = timerSince(item)

    expect(since).toBe(branchRuntimeStartedAt)
    expect(since).not.toBe(parentRowStartedAt * 1000)
  })
})

// The statusbar chip is a free-tier user's standing way in to a sign-in, and
// an interface mode decides whether the bar is mounted at all. Whatever a mode
// rests, a signed-out free-tier user keeps one visible Sign in.
describe('free-tier Sign in in every interface mode', () => {
  const freeTier = (available: boolean): FreeTierStatus => ({
    available,
    enabled: true,
    has_guest: available,
    label: 'Nous · free tier',
    model: 'nous/welcome',
    notice_pending: false
  })

  function signInChipVisible(): boolean {
    const { leftStatusbarItems, statusbarItems } = renderStatusbarItems()
    const chip = [...leftStatusbarItems, ...statusbarItems].find(item => item.id === 'free-tier')

    return $statusbarVisible.get() && chip !== undefined && !chip.hidden
  }

  beforeEach(() => markOnboardingDecided())

  afterEach(() => {
    $freeTierStatus.set(null)
    setOnboardingSurfaceActive('onboarding', false)
    setInterfaceMode('advanced')
  })

  it.each(INTERFACE_MODES)('shows the Sign in chip to a signed-out free-tier user in %s mode', mode => {
    setInterfaceMode(mode)
    $freeTierStatus.set(freeTier(true))

    expect(signInChipVisible()).toBe(true)
  })

  it('lets Simple rest the bar again once the user has signed in', () => {
    setInterfaceMode('simple')
    $freeTierStatus.set(freeTier(true))
    expect($statusbarVisible.get()).toBe(true)

    $freeTierStatus.set(freeTier(false))
    expect($statusbarVisible.get()).toBe(false)
  })

  it('shows the chip to a guest with connected apps but no trial, without the free model', () => {
    $freeTierStatus.set({ ...freeTier(false), has_guest: true })

    const { leftStatusbarItems, statusbarItems } = renderStatusbarItems()
    const chip = [...leftStatusbarItems, ...statusbarItems].find(item => item.id === 'free-tier')

    expect(signInChipVisible()).toBe(true)
    expect(chip?.title).toBe('Nous')
  })

  it('holds the chip while onboarding is open and brings it back after', () => {
    $freeTierStatus.set(freeTier(true))
    setOnboardingSurfaceActive('onboarding', true)
    expect(signInChipVisible()).toBe(false)

    setOnboardingSurfaceActive('onboarding', false)
    expect(signInChipVisible()).toBe(true)
  })
})

// A window plan's allowance is the ACCOUNT's, not the focused session's. Each session reports its
// own snapshot of it, taken at its own last call, so reading the gauge off the focused session (the
// old read) disagreed tab to tab on one account — and a fresh tab, whose session had not run yet,
// showed no item at all. The item reads one shared allowance per backend source and names its owner.
describe('statusbar plan usage — one allowance for every tab', () => {
  const gauge = { id: 'day', label: 'Today', provider: 'nous', resets_at_ms: 4_000_000_000_000, used_bp: 6_800 }

  function planUsageItem() {
    const { result } = renderHook(() => useStatusbarItems(statusbarOptions), { wrapper })

    return result.current.statusbarItems.find(item => item.id === 'plan-usage')
  }

  afterEach(() => {
    setActiveSessionId(null)
    $sessionStates.set({})
    resetPlanGauges()
  })

  it('shows the account allowance, named by its provider, on a tab that has not run yet', () => {
    setActiveSessionId('runtime-a')
    $sessionStates.set({
      'runtime-a': { ...createClientSessionState(), usage: { calls: 3, input: 1, output: 1, total: 2, plan_gauge: gauge } }
    } as never)

    const first = planUsageItem()

    expect(first?.hidden).toBeFalsy()
    expect(first?.label).toBe('Nous Portal · Today 68%')

    // Second tab: same account, its own session carries no gauge yet.
    setActiveSessionId('runtime-b')
    $sessionStates.set({ ...$sessionStates.get(), 'runtime-b': createClientSessionState() } as never)

    expect(planUsageItem()?.label).toBe('Nous Portal · Today 68%')
  })

  it('keeps the provider off a gauge that does not name one', () => {
    setActiveSessionId('runtime-a')
    $sessionStates.set({
      'runtime-a': {
        ...createClientSessionState(),
        usage: { calls: 3, input: 1, output: 1, total: 2, plan_gauge: { ...gauge, provider: undefined } }
      }
    } as never)

    expect(planUsageItem()?.label).toBe('Today 68%')
  })

  it("shows the focused session's own plan after a manual switch, never the spent Nous one", () => {
    // The reported bug: the plan hit 100% on Nous, the operator switched the chat to Claude by
    // hand. Both accounts have observations in this scope; the item must follow the chat's route
    // (Claude) and must not resurrect the Nous number because it is higher or arrived first.
    const nous = { id: 'week', label: 'This week', provider: 'nous', resets_at_ms: 4_000_000_000_000, used_bp: 10_000 }

    const claude = {
      id: 'week',
      label: 'Current week',
      provider: 'claude-subscription-directsdk-experimental',
      resets_at_ms: 4_000_000_000_000,
      used_bp: 4_200
    }

    setActiveSessionId('runtime-a')
    $sessionStates.set({
      'runtime-old': {
        ...createClientSessionState(),
        provider: 'nous',
        usage: { calls: 1, input: 1, output: 1, total: 1, plan_gauge: nous }
      },
      'runtime-a': {
        ...createClientSessionState(),
        provider: 'claude-subscription-directsdk-experimental',
        usage: { calls: 2, input: 1, output: 1, total: 2, plan_gauge: claude }
      }
    } as never)

    const item = planUsageItem()

    expect(item?.hidden).toBeFalsy()
    expect(item?.label).toBe('Claude Subscription · Week 42%')
    expect(item?.title).toContain('42% of your plan')
  })
})

// A provider fallback carries the turn on another provider while the chat keeps its own route.
// The allowance is spent at exactly that moment, so the item must not go blank: it names the
// primary, its spent allowance and the provider that is actually answering.
describe('statusbar plan usage — a fallback carries the turn', () => {
  const gauge = { id: 'day', label: 'Today', provider: 'nous', resets_at_ms: 4_000_000_000_000, used_bp: 10_000 }

  const route = {
    fallback_active: true,
    model: 'deepseek-v4.1-flash',
    primary_model: 'deepseek/deepseek-v4.1-flash',
    primary_provider: 'nous',
    provider: 'ollama-cloud'
  }

  function planUsageItem() {
    const { result } = renderHook(() => useStatusbarItems(statusbarOptions), { wrapper })

    return result.current.statusbarItems.find(item => item.id === 'plan-usage')
  }

  afterEach(() => {
    setActiveSessionId(null)
    $currentUsage.set({ calls: 0, input: 0, output: 0, total: 0 })
    $sessionStates.set({})
    resetPlanGauges()
  })

  it('reads primary · allowance → the provider answering', () => {
    setActiveSessionId('runtime-a')
    $currentUsage.set({ calls: 4, input: 1, output: 1, total: 2, plan_gauge: gauge, route })

    const item = planUsageItem()

    expect(item?.hidden).toBeFalsy()
    expect(item?.label).toBe('Nous Portal · Today 100% → Ollama Cloud')
    expect(item?.title).toContain('Nous Portal is at 100% used')
    expect(item?.title).toContain('answering on Ollama Cloud')
  })

  it('still names the swap when no allowance gauge is known', () => {
    setActiveSessionId('runtime-a')
    $currentUsage.set({ calls: 4, input: 1, output: 1, total: 2, route })

    const item = planUsageItem()

    expect(item?.hidden).toBeFalsy()
    expect(item?.label).toBe('Nous Portal → Ollama Cloud')
    expect(item?.title).toContain('answers are coming from Ollama Cloud')
  })

  it('keeps the plain allowance when no fallback is active', () => {
    setActiveSessionId('runtime-a')
    $currentUsage.set({ calls: 4, input: 1, output: 1, total: 2, plan_gauge: { ...gauge, used_bp: 6_800 } })

    expect(planUsageItem()?.label).toBe('Nous Portal · Today 68%')
  })

  // A refusal is not an allowance problem. Reported live: a Claude plan at 42% read "at 42% used,
  // resets in 2h — this chat is answering on Ollama Cloud until then" because a content-filter
  // refusal had switched providers. The percentage and its reset are the wrong story for every
  // cause outside the allowance family, so the bar names the cause instead.
  it('names a refusal as the cause instead of the plan allowance', () => {
    setActiveSessionId('runtime-a')
    $currentUsage.set({
      calls: 4,
      input: 1,
      output: 1,
      total: 2,
      plan_gauge: { ...gauge, used_bp: 4_200 },
      route: { ...route, reason: 'content_policy_blocked' }
    })

    const item = planUsageItem()

    expect(item?.hidden).toBeFalsy()
    // No percentage in the label: sitting a live 42% next to an arrow is what read as "spent".
    expect(item?.label).toBe('Nous Portal → Ollama Cloud')
    expect(item?.title).toContain('refused this turn on content policy')
    expect(item?.title).toContain('not because of your plan')
    expect(item?.title).not.toContain('42% used')
  })

  it('keeps the allowance story for a rate-limit fallback', () => {
    setActiveSessionId('runtime-a')
    $currentUsage.set({
      calls: 4,
      input: 1,
      output: 1,
      total: 2,
      plan_gauge: gauge,
      route: { ...route, reason: 'rate_limit' }
    })

    const item = planUsageItem()

    expect(item?.label).toBe('Nous Portal · Today 100% → Ollama Cloud')
    expect(item?.title).toContain('Nous Portal is at 100% used')
  })
})

describe('context meter beside an agentless breakdown', () => {
  const agentless: ContextBreakdown = {
    categories: [{ color: '#888', id: 'system_prompt', label: 'System prompt', tokens: 3_200 }],
    context_estimated: false,
    context_max: 0,
    context_percent: 0,
    context_source: 'provider_usage',
    context_used: 0,
    estimated_total: 3_200,
    model: ''
  }

  const measured: UsageStats = {
    calls: 1,
    context_max: 100_000,
    context_percent: 40,
    context_used: 40_000,
    input: 100,
    output: 10,
    total: 110
  }

  async function contextItem(sessionUsage: UsageStats) {
    setStatusbarItemVisible('context-usage', true)
    setActiveSessionId('s1')
    $currentUsage.set(measured)
    $sessionStates.set({ s1: { ...createClientSessionState(), usage: sessionUsage } as never })

    const requestGateway = vi.fn(async (method: string) =>
      method === 'session.context_breakdown' ? agentless : undefined
    ) as never

    const { result } = renderHook(
      () =>
        useStatusbarItems({
          agentsOpen: false,
          changeSessionCwd: async () => {},
          chatOpen: true,
          commandCenterOpen: false,
          extraLeftItems: [],
          extraRightItems: [],
          freshDraftReady: false,
          gatewayState: 'ready',
          inferenceStatus: null,
          openAgents: () => {},
          openCommandCenterSection: () => {},
          requestGateway,
          statusSnapshot: null,
          toggleCommandCenter: () => {}
        }),
      { wrapper }
    )

    await act(async () => {
      for (let i = 0; i < 5; i++) {
        await Promise.resolve()
      }
    })

    return result.current.statusbarItems.find(entry => entry.id === 'context-usage')
  }

  afterEach(() => {
    setActiveSessionId(null)
    $currentUsage.set({ calls: 0, input: 0, output: 0, total: 0 })
    $sessionStates.set({})
  })

  it("keeps the session's measured reading and still hands the popover the categories", async () => {
    const item = await contextItem(measured)

    expect(item?.label).toBe(usageContextLabel(measured))
    expect(item?.detail).toBeDefined()

    const panel = item?.menuContent

    expect(isValidElement<{ breakdown: ContextBreakdown | null }>(panel) && panel.props.breakdown).toBe(agentless)
  })

  it("never borrows another session's reading from the global usage", async () => {
    const item = await contextItem({ calls: 0, input: 0, output: 0, total: 0 })

    expect(item?.label).not.toBe(usageContextLabel(measured))
  })
})
