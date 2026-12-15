import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useDelayedTrue } from './use-delayed-true'

afterEach(() => {
  vi.useRealTimers()
})

describe('useDelayedTrue', () => {
  it('stays false while the flag is a blip shorter than the delay', () => {
    // The transcript-suppression settle relies on this: a session-list refresh
    // that flips the route/selection mismatch for two frames must never reach
    // the screen, because acting on it blanks the whole chat.
    vi.useFakeTimers()
    const { result, rerender } = renderHook(({ active }) => useDelayedTrue(active, 150), {
      initialProps: { active: false }
    })

    rerender({ active: true })
    act(() => {
      vi.advanceTimersByTime(100)
    })
    expect(result.current).toBe(false)

    rerender({ active: false })
    act(() => {
      vi.advanceTimersByTime(500)
    })
    expect(result.current).toBe(false)
  })

  it('turns true once the flag holds past the delay and false the moment it drops', () => {
    vi.useFakeTimers()
    const { result, rerender } = renderHook(({ active }) => useDelayedTrue(active, 150), {
      initialProps: { active: true }
    })

    expect(result.current).toBe(false)

    act(() => {
      vi.advanceTimersByTime(150)
    })
    expect(result.current).toBe(true)

    rerender({ active: false })
    expect(result.current).toBe(false)
  })
})
