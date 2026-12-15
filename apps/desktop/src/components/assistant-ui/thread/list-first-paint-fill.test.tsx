import { AssistantRuntimeProvider, type ThreadMessage, useExternalStoreRuntime } from '@assistant-ui/react'
import { act, render } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { PaneLifecycleContext, PaneVisibleContext } from '@/components/pane-shell/pane-visibility'

import { stubThreadEnvironment, stubThreadViewportSize } from '../test-utils'

import { SESSION_SWITCHING_ATTRIBUTE } from './session-switching'

import { Thread } from '.'

stubThreadEnvironment()
stubThreadViewportSize()

const CLIENT_H = 600
const GROUP_H = 400
let clientHeightValue = CLIENT_H

const mountedGroups = (container: HTMLElement) =>
  container.querySelectorAll('[data-slot="aui_message-group"]').length

/**
 * Fixture geometry: each mounted group is GROUP_H tall and the scroller is
 * never shorter than its viewport (a real scroller clamps scrollHeight >=
 * clientHeight). The 8-unit first-paint slice is one group — shorter than the
 * viewport, the "text too high, then it adjusts" shape.
 */
Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
  configurable: true,
  get(this: HTMLElement) {
    const groups = this.ownerDocument.querySelectorAll('[data-slot="aui_message-group"]').length

    return Math.max(clientHeightValue, groups * GROUP_H)
  }
})
Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
  configurable: true,
  get: () => clientHeightValue
})

beforeEach(() => {
  clientHeightValue = CLIENT_H
  window.localStorage.clear()
})

/** Deterministic rAF queue: the restore settle loop advances one frame per step. */
function installFrameQueue() {
  const originalRaf = globalThis.requestAnimationFrame
  const originalCancel = globalThis.cancelAnimationFrame
  const pending = new Map<number, FrameRequestCallback>()
  let nextId = 0

  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
    const id = ++nextId
    pending.set(id, callback)

    return id
  })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => {
    pending.delete(id)
  })

  return {
    pendingCount: () => pending.size,
    restore() {
      vi.stubGlobal('requestAnimationFrame', originalRaf)
      vi.stubGlobal('cancelAnimationFrame', originalCancel)
    },
    async step(count = 1) {
      for (let index = 0; index < count; index += 1) {
        await act(async () => {
          const batch = [...pending.values()]
          pending.clear()

          for (const callback of batch) {
            callback(performance.now())
          }

          await new Promise<void>(resolve => window.setTimeout(resolve, 0))
        })
      }
    }
  }
}

const createdAt = new Date('2026-08-01T00:00:00.000Z')

// Heavy enough that one turn alone outweighs FIRST_PAINT_BUDGET (8 units): the
// first paint mounts only the newest turn.
const heavyText = 'x'.repeat(5000)

function heavyTranscript(turns: number): ThreadMessage[] {
  return Array.from({ length: turns }, (_, index) => [
    {
      id: `u-${index}`,
      role: 'user',
      content: [{ type: 'text', text: heavyText }],
      attachments: [],
      createdAt,
      metadata: { custom: {} }
    } as ThreadMessage,
    {
      id: `a-${index}`,
      role: 'assistant',
      content: [{ type: 'text', text: heavyText }],
      status: { type: 'complete', reason: 'stop' },
      createdAt,
      metadata: { unstable_state: null, unstable_annotations: [], unstable_data: [], steps: [], custom: {} }
    } as ThreadMessage
  ]).flat()
}

function Harness({ turns = 8, sessionKey = 'long' }: { sessionKey?: string; turns?: number }) {
  const runtime = useExternalStoreRuntime<ThreadMessage>({
    isRunning: false,
    messages: heavyTranscript(turns),
    onNew: async () => {}
  })

  return (
    <div data-chat-surface="">
      <AssistantRuntimeProvider runtime={runtime}>
        <Thread sessionKey={sessionKey} />
      </AssistantRuntimeProvider>
    </div>
  )
}

interface FrameSample {
  groups: number
  mask: string | null
  scrollHeight: number
  scrollTop: number
}

describe('first-paint fill under the switch mask', () => {
  it('fills the slice under the mask and lifts it bottom-pinned, never showing an unmasked top-aligned tail', async () => {
    const frames = installFrameQueue()

    try {
      const { container } = render(<Harness />)
      const surface = container.querySelector<HTMLElement>('[data-chat-surface]')!
      const viewport = container.querySelector('[data-slot="aui_thread-viewport"]') as HTMLElement

      // First paint: the 8-unit budget mounts only the newest turn, shorter
      // than the viewport, with the mask up and the "Show earlier" affordance.
      expect(mountedGroups(container)).toBe(1)
      expect(surface.getAttribute(SESSION_SWITCHING_ATTRIBUTE)).toBe('true')
      expect(container.textContent).toContain('Show earlier')

      const trace: FrameSample[] = []

      for (let frame = 0; frame < 20; frame += 1) {
        await frames.step(1)
        trace.push({
          groups: mountedGroups(container),
          mask: surface.getAttribute(SESSION_SWITCHING_ATTRIBUTE),
          scrollHeight: viewport.scrollHeight,
          scrollTop: viewport.scrollTop
        })

        if (surface.getAttribute(SESSION_SWITCHING_ATTRIBUTE) === null) {
          break
        }
      }

      const masked = trace.filter(sample => sample.mask === 'true')
      const released = trace.find(sample => sample.mask === null)

      // The fill happened under the mask: the slice grew from its first paint
      // before the mask lifted.
      expect(masked.length).toBeGreaterThan(0)
      expect(masked.some(sample => sample.groups > 1)).toBe(true)

      // Every masked frame is bottom-pinned for the height it currently has —
      // no frame shows the partial transcript top-aligned in the open.
      for (const sample of masked) {
        expect(sample.scrollTop).toBe(sample.scrollHeight - CLIENT_H)
      }

      // The mask lifts only on the filled slice, still bottom-pinned; the
      // later backfill keeps it pinned.
      expect(released).toBeTruthy()
      expect(released!.groups).toBeGreaterThanOrEqual(2)
      expect(released!.scrollHeight).toBeGreaterThan(CLIENT_H + 96)
      expect(released!.scrollTop).toBe(released!.scrollHeight - CLIENT_H)

      await frames.step(10)

      expect(surface.getAttribute(SESSION_SWITCHING_ATTRIBUTE)).toBeNull()
      expect(viewport.scrollTop).toBe(viewport.scrollHeight - CLIENT_H)
    } finally {
      frames.restore()
    }
  })

  it('leaves a hidden pane to its clamped backfill: no switch mask, no first-paint fill', async () => {
    const frames = installFrameQueue()

    try {
      const { container } = render(
        <PaneVisibleContext.Provider value={false}>
          <PaneLifecycleContext.Provider value="hot-hidden">
            <Harness sessionKey="hidden" turns={60} />
          </PaneLifecycleContext.Provider>
        </PaneVisibleContext.Provider>
      )
      const surface = container.querySelector<HTMLElement>('[data-chat-surface]')!

      expect(mountedGroups(container)).toBe(1)
      expect(surface.getAttribute(SESSION_SWITCHING_ATTRIBUTE)).toBeNull()

      for (let frame = 0; frame < 30; frame += 1) {
        await frames.step(1)
        expect(surface.getAttribute(SESSION_SWITCHING_ATTRIBUTE)).toBeNull()
      }

      // The hidden pane's budget is its clamped retention page (40 units ->
      // the 8-group floor here), never the visible pane's doubled fill.
      expect(mountedGroups(container)).toBe(8)
    } finally {
      frames.restore()
    }
  })
})
