import { useDelayedTrue } from '@/hooks/use-delayed-true'
import type { SessionInfo } from '@/types/hermes'

import { isRouteSessionMismatch } from '../route-session-state'

/**
 * How long a route/selection mismatch must hold before the transcript is
 * dropped for the loader.
 *
 * The mismatch is computed from live store state, and a session-list refresh
 * can leave the routed row momentarily unresolvable (or rebind the runtime
 * before its state entry lands) for two or three frames. Acting on that blip
 * blanks the whole transcript and gates the composer — measured live at 2–4
 * frames a time, four times in ten seconds, every one of them landing on a
 * sidebar or session-list update. A genuine navigation still suppresses, one
 * paint later; nothing can leak into the other chat in the settle window
 * because the composer's scope is keyed to the ROUTE, not to the selection.
 */
export const ROUTE_SESSION_SUPPRESS_SETTLE_MS = 150

/**
 * Whether the visible transcript should be suppressed (dropped for the loader)
 * because the route names a different conversation.
 *
 * Settled, not raw: see ROUTE_SESSION_SUPPRESS_SETTLE_MS.
 */
export function useRouteSessionSuppression(input: {
  activeRuntimeId: null | string
  contextSwitching: boolean
  isPrimary: boolean
  messagesEmpty: boolean
  routedSessionId: null | string
  selectedSessionId: null | string
  sessions: readonly Pick<SessionInfo, '_lineage_root_id' | 'id'>[]
  transcriptStoredSessionId: null | string
}): boolean {
  const mismatch =
    input.isPrimary &&
    isRouteSessionMismatch(input.routedSessionId, input.selectedSessionId, input.sessions, {
      activeRuntimeId: input.activeRuntimeId,
      contextSwitching: input.contextSwitching,
      messagesEmpty: input.messagesEmpty,
      transcriptStoredSessionId: input.transcriptStoredSessionId
    })

  return useDelayedTrue(mismatch, ROUTE_SESSION_SUPPRESS_SETTLE_MS)
}
