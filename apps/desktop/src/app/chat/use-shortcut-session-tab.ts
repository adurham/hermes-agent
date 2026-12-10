import { useCallback } from 'react'

import { newSessionTabTarget, openNewSessionTab } from './new-session-tab'

type OpenNewSessionTile = Parameters<typeof openNewSessionTab>[0]

/**
 * FORK: the ⌘T handler (session.newTab). It opens a Hermes-agent session tab, never a chat with whichever bot
 * Bot Mode has selected, unless `display.new_tab_target` in config.yaml says "workspace", which restores the
 * contextual bot target. The tab-strip "+" always keeps the contextual target: it calls `openNewSessionTab`
 * directly. The callback depends on the resolved target, not the config record, so it stays stable across
 * config refetches.
 */
export function useShortcutSessionTab(openNewSessionTile: OpenNewSessionTile, display: unknown): () => void {
  const target = newSessionTabTarget(display)

  return useCallback(() => openNewSessionTab(openNewSessionTile, { target }), [openNewSessionTile, target])
}
