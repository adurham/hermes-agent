import { atom } from 'nanostores'

import type { useSessionActions } from '@/app/session/hooks/use-session-actions'
import { $workspaceMode, $workspaceNewSessionTarget, $workspaceOwnerKey } from '@/components/pane-shell/workspace-scope'
import { type AgentProfileRoute, normalizeProfileKey } from '@/store/profile'

import type { NewSessionSplitHandler } from './new-session-drag'
import { frontUntouchedDraftTab } from './reuse-draft-tab'

type OpenNewSessionTile = ReturnType<typeof useSessionActions>['openNewSessionTile']
type TabTarget = Parameters<NewSessionSplitHandler>[1]

/**
 * `workspace` (default): the historical behavior — Bot Mode aims the new tab
 * at the selected bot's own profile. `agent`: ignore the Bot Mode workspace
 * target and always open the ambient Hermes-agent session. The keyboard
 * shortcut (session.newTab, ⌘T) resolves its target from `display.new_tab_target`
 * (see `newSessionTabTarget`) and defaults to `agent`: a new TAB is a Hermes
 * session, whatever agent the workspace currently points at. The tab-strip "+"
 * keeps `workspace` so it stays a contextual "new chat with this bot" inside
 * Bot Mode.
 */
export type NewSessionTabTarget = 'agent' | 'workspace'

/**
 * FORK: `display.new_tab_target` in config.yaml → the session.newTab target.
 * "workspace" restores Bot Mode's contextual aim; anything else — "agent", an
 * absent key, or a config record that has not loaded yet — keeps the fork
 * default: the Hermes agent.
 */
export function newSessionTabTarget(display: unknown): NewSessionTabTarget {
  const value = (display as { new_tab_target?: unknown } | null | undefined)?.new_tab_target

  return value === 'workspace' ? 'workspace' : 'agent'
}

/** The tab-strip "+" / ⌘T create, which has no explicit owner. */
const DEFAULT_TAB_KEY = 'default'

/** Which new-tab creates are still waiting on `session.create`, by `newSessionTabKey`. A draft
 *  tab only exists once the create answers, which over a remote or busy gateway takes long
 *  enough to read as a dead click; the "+" that started it reads this to show it is working. */
export const $pendingNewSessionTabs = atom<ReadonlySet<string>>(new Set())

/** The identity of a new-tab request: same owner, same folder, same drop slot = same tab. */
export function newSessionTabKey(target?: TabTarget): string {
  if (!target) {
    return DEFAULT_TAB_KEY
  }

  const route: AgentProfileRoute | null | undefined = target.route

  return JSON.stringify([
    route?.connectionId ?? null,
    normalizeProfileKey(route?.targetProfile || route?.profile || target.profile) ?? null,
    target.cwd ?? null,
    target.anchor ?? null,
    target.before ?? null
  ])
}

const pendingCreates = new Map<string, Promise<void>>()

/** Run `create` unless one for `key` is still in flight. Clicks made while the first create waits
 *  on the gateway belong to that pending tab (the create fronts it when it lands) rather than each
 *  minting a twin "Untitled chat". Clears on success or failure, so a failed create never latches. */
function singleFlight(key: string, create: () => Promise<void>): void {
  if (pendingCreates.has(key)) {
    return
  }

  const publish = () => $pendingNewSessionTabs.set(new Set(pendingCreates.keys()))

  const pending = create().finally(() => {
    if (pendingCreates.get(key) === pending) {
      pendingCreates.delete(key)
      publish()
    }
  })

  pendingCreates.set(key, pending)
  publish()
}

/**
 * The tab-strip "+" and ⌘T: open a new session as its own tab (stacked into
 * the workspace zone) WITHOUT polluting the session list. Created
 * `listed: false`, so each new tab's in-memory session stays out of the
 * sidebar until its first message persists a turn and a refresh surfaces it —
 * Cursor-style. Several may be open, but only one blank: an untouched draft
 * (main or a tab) of the default owner is fronted instead of minting a
 * twin, and so is a draft still being created (#145594).
 *
 * Bot Mode aims the "+" at the selected bot's own profile. Anything short of
 * an exact route — a group chat's `blocked` target, an orphaned roster row —
 * falls THROUGH to the ordinary session rather than refusing: the main strip
 * carries plain session tabs alongside bot chats, so a "+" there must never
 * be dead just because the sidebar's current selection has nowhere to route.
 *
 * FORK: with `target: 'agent'` — the ⌘T keybind's default, from
 * `display.new_tab_target` — the Bot Mode branch is skipped entirely, so the
 * shortcut opens a Hermes-agent session tab instead of another agent's chat.
 * The "+" passes no target and therefore keeps the contextual behavior above.
 */
export function openNewSessionTab(
  openNewSessionTile: OpenNewSessionTile,
  options?: { target?: NewSessionTabTarget }
): void {
  const target = options?.target ?? 'workspace'
  const workspaceOwnerKey = $workspaceOwnerKey.get()
  const workspaceNewSessionTarget = $workspaceNewSessionTarget.get()

  if (
    target !== 'agent' &&
    $workspaceMode.get() === 'bots' &&
    workspaceNewSessionTarget?.kind === 'route' &&
    workspaceOwnerKey
  ) {
    void openNewSessionTile('center', {
      listed: false,
      route: workspaceNewSessionTarget.route,
      workspaceScope: {
        ownerRoute: workspaceNewSessionTarget.route,
        workspaceMode: 'bots',
        workspaceOwnerKey
      }
    })

    return
  }

  if (pendingCreates.has(DEFAULT_TAB_KEY) || frontUntouchedDraftTab()) {
    return
  }

  singleFlight(DEFAULT_TAB_KEY, () => openNewSessionTile('center', { listed: false }))
}

/**
 * A sidebar New chat that stacks a tab (an agent card's "+" while main holds a chat, or a center
 * drop): the same unlisted draft tab, single-flight per target like the tab-strip "+", so a
 * second click during a slow `session.create` does not open a twin.
 *
 * A project's "+" is not latched: each click arms its own pending project claim before it gets
 * here, and only the create that carries a claim clears it, so a joined click would strand its
 * claim (a phantom "New chat" row), and folderless projects of one agent share a key.
 */
export function openNewSessionTabFor(openNewSessionTile: OpenNewSessionTile, target?: TabTarget): void {
  const create = () => openNewSessionTile('center', { ...target, listed: false })

  if (target?.claimPendingProject) {
    void create()

    return
  }

  singleFlight(newSessionTabKey(target), create)
}
