import { AssistantRuntimeProvider, type ThreadMessage, ThreadPrimitive, useAuiState } from '@assistant-ui/react'
import { act, cleanup, render, screen } from '@testing-library/react'
import { useEffect } from 'react'
import { afterEach, expect, it, vi } from 'vitest'

import { useRuntimeMessageRepository } from '@/app/chat/runtime-repository'
import { MessageRenderBoundary } from '@/components/assistant-ui/message-render-boundary'
import { ContribBoundary } from '@/contrib/react/boundary'
import type { ChatMessage } from '@/lib/chat-messages'
import { useIncrementalExternalStoreRuntime } from '@/lib/incremental-external-store-runtime'

// The pane-wide "refresh": a mounted row whose message id changes in place re-renders its
// MessageByIdProvider with a new id, a descendant's store lookup misses for a beat
// (`useClientLookup: Key "..." not found`), MessageRenderBoundary swaps the row for null, and the
// provider's teardown used to throw `Tried to unmount a fiber that is already unmounted` for the
// tap fiber the discarded render had created. That throw is not a lookup race, so it unwound
// past the row boundary to the pane's ErrorBoundary, which remounted the whole workspace: the
// transcript's scroll reset and every composer under it was rebuilt.

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const message = (id: string, role: 'assistant' | 'user', text: string) =>
  ({ content: text, id, parts: [{ text, type: 'text' }], role, text, timestamp: 1000 }) as unknown as ChatMessage

let lookupRace = false
let paneMounts = 0

function Row() {
  const role = useAuiState(s => s.message.role)

  if (lookupRace) {
    throw new Error('useClientLookup: Key "m1" not found')
  }

  return <div data-testid="row">{role}</div>
}

function PaneSentinel() {
  useEffect(() => {
    paneMounts += 1
  }, [])

  return null
}

const COMPONENTS = { AssistantMessage: Row, UserMessage: Row }

function Pane({ id, messages }: { id: string; messages: ChatMessage[] }) {
  const repository = useRuntimeMessageRepository(messages)

  const runtime = useIncrementalExternalStoreRuntime<ThreadMessage>({
    isRunning: false,
    messageRepository: repository,
    onNew: async () => {}
  })

  return (
    <ContribBoundary id="workspace">
      <PaneSentinel />
      <AssistantRuntimeProvider runtime={runtime}>
        <MessageRenderBoundary resetKey={id}>
          <ThreadPrimitive.Unstable_MessageById components={COMPONENTS} messageId={id} />
        </MessageRenderBoundary>
      </AssistantRuntimeProvider>
    </ContribBoundary>
  )
}

it('keeps the pane mounted when a row switches message ids while its lookup races', async () => {
  const errors: string[] = []

  vi.spyOn(console, 'error').mockImplementation((...args) => {
    errors.push(args.map(String).join(' '))
  })

  lookupRace = false
  paneMounts = 0

  const messages = [message('m1', 'assistant', 'one'), message('m2', 'assistant', 'two')]
  const view = render(<Pane id="m1" messages={messages} />)

  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 20))
  })

  expect(screen.getByTestId('row').textContent).toBe('assistant')

  lookupRace = true

  await act(async () => {
    view.rerender(<Pane id="m2" messages={messages} />)
  })

  lookupRace = false

  await act(async () => {
    await new Promise(resolve => setTimeout(resolve, 50))
  })

  expect(errors.filter(line => line.includes('[error-boundary:'))).toEqual([])
  expect(paneMounts).toBe(1)
  expect(screen.getByTestId('row').textContent).toBe('assistant')
})
