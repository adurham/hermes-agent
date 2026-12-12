import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { expect, it } from 'vitest'

// Unstable_MessageById swaps its provider's id IN PLACE when only the prop changes, and the
// provider's tap resources are not safe to re-key mid-render (see message-id-swap.test.tsx). The
// row's own React key is deliberately stable across id changes (row-keys.ts), so the message
// element itself must carry the id as its key: an id change then remounts the provider cleanly.
// Pinned on the source because the seam is one JSX attribute inside a memoized row.
const source = (name: string) => readFileSync(fileURLToPath(new URL(name, import.meta.url)), 'utf8')
const tagsIn = (name: string) => source(name).match(/<ThreadPrimitive\.Unstable_MessageById\b[^>]*?\/>/gs) ?? []

it.each(['list.tsx', 'response-group.tsx'])('%s keys every Unstable_MessageById', file => {
  const tags = tagsIn(file)

  expect(tags.length).toBeGreaterThan(0)

  for (const tag of tags) {
    expect(tag).toMatch(/\bkey=\{/)
  }
})

it("keys the turn row's standalone message by the very id it shows", () => {
  const standalone = tagsIn('list.tsx').filter(tag => tag.includes('messageId={group.id}'))

  expect(standalone).toHaveLength(1)
  expect(standalone[0]).toMatch(/\bkey=\{group\.id\}/)
})
