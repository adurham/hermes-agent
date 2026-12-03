import { findGroup, findGroupOfPane, type LayoutNode } from '@/components/pane-shell/tree/model'

import { TILE_PANE_PREFIX } from './session-focus'

/** The strip slot a mirrored session tile re-adopts into — resolved against
 *  the LIVE tree at insert time, from the replay array (`$sessionTiles` IS the
 *  strip order; session-states re-sorts it on every tree change).
 *
 *  The slot is "before the next tab in that array already in the target
 *  group". Capturing the slot at registration can name a pane that hasn't been
 *  adopted yet, and a persisted slot from an earlier drop goes stale the
 *  moment the strip is re-ordered — either way the insert falls through to
 *  APPEND, which is how a tab the user had dragged came back at the END of the
 *  strip after a reconnect/reload re-adopted the panes.
 *
 *  A persisted slot naming a NON-tile pane still wins: array order cannot
 *  express "left of the main tab", so `before: 'workspace'` (kept fresh by
 *  session-states' tree listener) is the only record of that slot. */
export function stripSlotBefore(
  tiles: readonly { before?: null | string; storedSessionId: string }[],
  storedSessionId: string,
  tree: LayoutNode,
  groupId: string
): null | string | undefined {
  const group = findGroup(tree, groupId)
  const persisted = tiles.find(tile => tile.storedSessionId === storedSessionId)?.before

  // A slot against the MAIN tab (or any non-tile neighbour) is authoritative
  // and resolvable — array order cannot express "left of main", so consulting
  // the array first would silently move such a tab back behind the main tab.
  if (persisted && !persisted.startsWith(TILE_PANE_PREFIX) && group?.panes.includes(persisted)) {
    return persisted
  }

  const at = tiles.findIndex(tile => tile.storedSessionId === storedSessionId)

  if (at >= 0) {
    const rank = new Map(tiles.map((tile, index) => [tile.storedSessionId, index]))

    const next = group?.panes.find(
      id => id.startsWith(TILE_PANE_PREFIX) && (rank.get(id.slice(TILE_PANE_PREFIX.length)) ?? -1) > at
    )

    if (next) {
      return next
    }
  }

  return null
}

/** Reorder tiles to match layout-tree encounter order (stored ids in the order
 *  their `session-tile:` panes are walked). Restore replays the array through
 *  sequential adoption (each center tile APPENDS after the ones before it), so
 *  array order IS strip order — see `before` in the tile mirror for the one
 *  slot array order cannot express (a tab left of the main tab).
 *
 *  Only tiles the tree actually PLACES take part: a tile whose pane is absent
 *  (a scope swap mid-prune, a pending open, the other mode's tree) is unranked,
 *  not last. Ranking it `Infinity` used to sort it to the END of the array and
 *  PERSIST that — the next re-adoption then docked a tab at the end of the
 *  strip instead of the slot the user had dragged it to. Unranked tiles keep
 *  their current slots; the placed ones are re-ordered among those slots.
 *  Returns `null` when nothing moves so callers can skip a needless persist. */
export function orderTilesByTree<T extends { storedSessionId: string }>(
  tree: LayoutNode | null,
  tiles: readonly T[]
): null | T[] {
  if (!tree || tiles.length < 2) {
    return null
  }

  const order: string[] = []

  const walk = (node: LayoutNode) => {
    if (node.type === 'group') {
      for (const id of node.panes) {
        if (id.startsWith(TILE_PANE_PREFIX)) {
          order.push(id.slice(TILE_PANE_PREFIX.length))
        }
      }

      return
    }

    node.children.forEach(walk)
  }

  walk(tree)

  const rank = new Map(order.map((id, i) => [id, i]))
  const slots = tiles.map((tile, index) => (rank.has(tile.storedSessionId) ? index : -1))

  if (slots.every(slot => slot < 0)) {
    return null
  }

  const placed = tiles
    .filter(tile => rank.has(tile.storedSessionId))
    .sort((a, b) => rank.get(a.storedSessionId)! - rank.get(b.storedSessionId)!)

  const next = [...tiles]
  let at = 0

  for (const slot of slots) {
    if (slot >= 0) {
      next[slot] = placed[at++]
    }
  }

  return next.some((tile, i) => tile !== tiles[i]) ? next : null
}

/** ⌘W promotes the next chat stacked with workspace, then a chat in another
 *  zone. Walk from workspace's next strip slot and wrap to preceding slots. */
export function nextWorkspaceSession(
  tree: LayoutNode | null,
  tiles: readonly { storedSessionId: string }[]
): null | string {
  const group = tree ? findGroupOfPane(tree, 'workspace') : null

  if (!group) {
    return null
  }

  const idx = group.panes.indexOf('workspace')
  const ordered = [...group.panes.slice(idx + 1), ...group.panes.slice(0, idx).reverse()]

  for (const paneId of ordered) {
    if (paneId.startsWith(TILE_PANE_PREFIX)) {
      const storedSessionId = paneId.slice(TILE_PANE_PREFIX.length)

      if (tiles.some(t => t.storedSessionId === storedSessionId)) {
        return storedSessionId
      }
    }
  }

  // Another zone can still shift into main; otherwise closing main would
  // incorrectly create an empty draft while another chat remains open.
  for (const tile of tiles) {
    if (tree && findGroupOfPane(tree, `${TILE_PANE_PREFIX}${tile.storedSessionId}`)) {
      return tile.storedSessionId
    }
  }

  return null
}
