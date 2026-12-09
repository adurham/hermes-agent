import { describe, expect, it } from 'vitest'

import { findGroupOfPane, group, insertAtGroup, type LayoutNode } from '@/components/pane-shell/tree/model'

import { orderTilesByTree, stripSlotBefore } from './session-tile-order'

const T = (id: string) => `session-tile:${id}`

type Tile = { before?: null | string; storedSessionId: string }

const main = (panes: string[]): LayoutNode => group(panes, { active: panes[0], id: 'main' })

/** Replay adoption the way the mirror does: each tile inserted at ITS resolved
 *  slot against the tree as it stands after the previous inserts. */
function replay(tiles: Tile[], start: LayoutNode): string[] {
  let tree = start

  for (const tile of tiles) {
    const paneId = T(tile.storedSessionId)

    if (findGroupOfPane(tree, paneId)) {
      continue
    }

    const gid = findGroupOfPane(tree, 'workspace')!.id
    const before = stripSlotBefore(tiles, tile.storedSessionId, tree, gid)

    tree = insertAtGroup(tree, gid, paneId, 'center', before, false)!
  }

  return findGroupOfPane(tree, 'workspace')!.panes.map(id => id.replace('session-tile:', ''))
}

describe('orderTilesByTree', () => {
  it('ranks the tiles the tree places, in tree order', () => {
    const tiles: Tile[] = [{ storedSessionId: 'a' }, { storedSessionId: 'b' }, { storedSessionId: 'c' }]

    expect(orderTilesByTree(main(['workspace', T('c'), T('a'), T('b')]), tiles)?.map(t => t.storedSessionId)).toEqual([
      'c',
      'a',
      'b'
    ])
  })

  // A tile whose pane is momentarily absent (scope swap mid-prune, a pending
  // open) is UNRANKED, not last: ranking it Infinity sorted it to the end of
  // the persisted array, so the next re-adoption docked it at the END of the
  // strip — the "my dragged tab jumped to the end" report.
  it('keeps an absent tile in its slot instead of sorting it to the end', () => {
    const tiles: Tile[] = [{ storedSessionId: 'c' }, { storedSessionId: 'a' }, { storedSessionId: 'b' }]

    expect(orderTilesByTree(main(['workspace', T('a'), T('b')]), tiles)).toBeNull()
  })

  it('re-orders the placed tiles among the slots the absent ones occupy', () => {
    const tiles: Tile[] = [{ storedSessionId: 'c' }, { storedSessionId: 'a' }, { storedSessionId: 'b' }]

    expect(orderTilesByTree(main(['workspace', T('b'), T('a')]), tiles)?.map(t => t.storedSessionId)).toEqual([
      'c',
      'b',
      'a'
    ])
  })
})

describe('stripSlotBefore (re-adoption slot)', () => {
  it('appends when the tile is the LAST tab in the replay order — a full re-adoption lands in array order', () => {
    const tiles: Tile[] = [{ storedSessionId: 'c' }, { storedSessionId: 'a' }, { storedSessionId: 'b' }]

    expect(stripSlotBefore(tiles, 'b', main(['workspace']), 'main')).toBeNull()
  })

  // THE reported bug: the user drags a tab left, only that pane is re-adopted
  // (reconnect / scope swap), and appending parks it at the END again.
  it('slots a single re-adopted tile before the next tab from the replay order', () => {
    const tiles: Tile[] = [{ storedSessionId: 'c' }, { storedSessionId: 'a' }, { storedSessionId: 'b' }]

    expect(stripSlotBefore(tiles, 'c', main(['workspace', T('a'), T('b')]), 'main')).toBe(T('a'))
  })

  it('ignores a stale tile→tile slot once the array says otherwise', () => {
    const tiles: Tile[] = [{ before: T('b'), storedSessionId: 'a' }, { storedSessionId: 'b' }, { storedSessionId: 'c' }]

    // Array order puts c first; a's old "before b" must not win over it.
    expect(stripSlotBefore([tiles[2], tiles[0], tiles[1]], 'a', main(['workspace', T('b')]), 'main')).toBe(T('b'))
  })

  it('keeps a persisted slot that names the MAIN tab (array order cannot express it)', () => {
    const tiles: Tile[] = [{ before: 'workspace', storedSessionId: 'c' }, { storedSessionId: 'a' }]

    expect(stripSlotBefore(tiles, 'c', main(['workspace', T('a')]), 'main')).toBe('workspace')
  })
})

describe('re-adoption lands the dragged tab where the user put it', () => {
  it('replays a full teardown in array order', () => {
    const tiles: Tile[] = [{ storedSessionId: 'c' }, { storedSessionId: 'a' }, { storedSessionId: 'b' }]

    expect(replay(tiles, main(['workspace']))).toEqual(['workspace', 'c', 'a', 'b'])
  })

  it('puts the one missing tab back in its slot, not at the end', () => {
    const tiles: Tile[] = [{ storedSessionId: 'a' }, { storedSessionId: 'c' }, { storedSessionId: 'b' }]

    expect(replay(tiles, main(['workspace', T('a'), T('b')]))).toEqual(['workspace', 'a', 'c', 'b'])
  })

  it('restores a tab parked left of the main tab', () => {
    const tiles: Tile[] = [{ before: 'workspace', storedSessionId: 'c' }, { storedSessionId: 'a' }]

    expect(replay(tiles, main(['workspace', T('a')]))).toEqual(['c', 'workspace', 'a'])
  })

  it('restores a RUN of tabs parked left of the main tab, in order', () => {
    const tiles: Tile[] = [
      { before: 'workspace', storedSessionId: 'b' },
      { before: 'workspace', storedSessionId: 'c' },
      { storedSessionId: 'a' }
    ]

    expect(replay(tiles, main(['workspace', T('a')]))).toEqual(['b', 'c', 'workspace', 'a'])
  })
})
