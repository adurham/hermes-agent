import { useCallback } from 'react'

import { openNewSessionTab } from './new-session-tab'

type OpenNewSessionTile = Parameters<typeof openNewSessionTab>[0]

/**
 * FORK: the ⌘T handler (session.newTab). It always opens a Hermes-agent session tab, never a chat with
 * whichever bot Bot Mode has selected. The tab-strip "+" keeps the contextual target: it calls
 * `openNewSessionTab` directly, with no target.
 */
export function useShortcutSessionTab(openNewSessionTile: OpenNewSessionTile): () => void {
  return useCallback(() => openNewSessionTab(openNewSessionTile, { target: 'agent' }), [openNewSessionTile])
}
