import { useCallback } from 'react'

import { useHermesConfigRecord } from '@/app/hooks/use-config-record'

import { newSessionTabTarget, openNewSessionTab } from './new-session-tab'

type OpenNewSessionTile = Parameters<typeof openNewSessionTab>[0]

/**
 * FORK: the ⌘T handler (session.newTab). It opens a Hermes-agent session tab, never a chat with whichever bot
 * Bot Mode has selected, unless `display.new_tab_target` in config.yaml says "workspace", which restores the
 * contextual bot target. The tab-strip "+" always keeps the contextual target: it calls `openNewSessionTab`
 * directly. The hook reads the config record itself (upstream's v1.1.2 wiring refactor dropped the
 * `configRecord` local the fork's one-line call used), and depends on the resolved target, not the record,
 * so the callback stays stable across config refetches.
 */
export function useShortcutSessionTab(openNewSessionTile: OpenNewSessionTile): () => void {
  const record = useHermesConfigRecord()
  const target = newSessionTabTarget(record.data?.display)

  return useCallback(() => openNewSessionTab(openNewSessionTile, { target }), [openNewSessionTile, target])
}
