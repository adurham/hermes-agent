import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  $threadJumpButtonVisibleBySession,
  $threadMessagesBelowBySession,
  $threadScrolledUpBySession,
  FIRST_PAINT_OVERSCAN_PX,
  isOwnThreadScroll,
  nextTranscriptFillBudget,
  onScrollToBottomRequest,
  planThreadSettleStep,
  publishThreadAtBottom,
  publishThreadMessagesBelow,
  requestScrollToBottom,
  resetPublishedThreadScroll,
  resetThreadScroll,
  setThreadAtBottom,
  shouldApplyThreadScrollAnchor,
  shouldDisarmThreadFollow,
  THREAD_SCROLL_DISARM_EPSILON_PX,
  threadScrollStateFromMetrics,
  transcriptUnderfilled
} from './thread-scroll'

afterEach(() => {
  resetThreadScroll('session-a')
  resetThreadScroll('session-b')
})

describe('publishThreadAtBottom', () => {
  it('lets the visible pane flash the jump pill when the thread leaves the bottom', () => {
    publishThreadAtBottom(false, { paneVisible: true, sessionId: 'session-a' })

    expect(Boolean($threadJumpButtonVisibleBySession.get()['session-a'])).toBe(true)
    expect(Boolean($threadScrolledUpBySession.get()['session-a'])).toBe(true)
  })

  it('lets a stalled reader un-dim the composer while the jump pill stays', () => {
    publishThreadAtBottom(false, { paneVisible: true, sessionId: 'session-a' }, false)

    expect(Boolean($threadJumpButtonVisibleBySession.get()['session-a'])).toBe(true)
    expect(Boolean($threadScrolledUpBySession.get()['session-a'])).toBe(false)
  })

  it('ignores stick-to-bottom misses from a hidden keep-alive pane', () => {
    setThreadAtBottom(true, 'session-a')

    publishThreadAtBottom(false, { paneVisible: false, sessionId: 'session-a' })

    expect(Boolean($threadJumpButtonVisibleBySession.get()['session-a'])).toBe(false)
    expect(Boolean($threadScrolledUpBySession.get()['session-a'])).toBe(false)
  })

  it("keeps the visible pane's scrolled-up chrome when a hidden pane publishes", () => {
    publishThreadAtBottom(false, { paneVisible: true, sessionId: 'session-a' })

    publishThreadAtBottom(true, { paneVisible: false, sessionId: 'session-a' })

    expect(Boolean($threadJumpButtonVisibleBySession.get()['session-a'])).toBe(true)
    expect(Boolean($threadScrolledUpBySession.get()['session-a'])).toBe(true)
  })
})

describe('resetPublishedThreadScroll', () => {
  it('resets only the unmounting session, including its message count', () => {
    for (const sessionId of ['session-a', 'session-b']) {
      publishThreadAtBottom(false, { paneVisible: true, sessionId })
      publishThreadMessagesBelow(7, { paneVisible: true, sessionId })
    }

    resetPublishedThreadScroll({ paneVisible: true, sessionId: 'session-a' })

    expect($threadJumpButtonVisibleBySession.get()['session-a']).toBeUndefined()
    expect($threadScrolledUpBySession.get()['session-a']).toBeUndefined()
    expect($threadMessagesBelowBySession.get()['session-a']).toBeUndefined()
    expect($threadJumpButtonVisibleBySession.get()['session-b']).toBe(true)
    expect($threadScrolledUpBySession.get()['session-b']).toBe(true)
    expect($threadMessagesBelowBySession.get()['session-b']).toBe(7)
  })

  it('preserves mirror references on no-op ticks, hidden publications, and missing identities', () => {
    publishThreadAtBottom(false, { paneVisible: true, sessionId: 'session-a' })
    publishThreadMessagesBelow(7, { paneVisible: true, sessionId: 'session-a' })
    const flags = $threadScrolledUpBySession.get()
    const jump = $threadJumpButtonVisibleBySession.get()
    const counts = $threadMessagesBelowBySession.get()

    publishThreadAtBottom(false, { paneVisible: true, sessionId: 'session-a' })
    publishThreadMessagesBelow(7, { paneVisible: true, sessionId: 'session-a' })
    publishThreadMessagesBelow(0, { paneVisible: false, sessionId: 'session-a' })
    resetPublishedThreadScroll({ paneVisible: false, sessionId: 'session-a' })
    publishThreadAtBottom(false, { paneVisible: true, sessionId: null })
    publishThreadMessagesBelow(12, { paneVisible: true, sessionId: null })
    resetThreadScroll(null)

    expect($threadScrolledUpBySession.get()).toBe(flags)
    expect($threadJumpButtonVisibleBySession.get()).toBe(jump)
    expect($threadMessagesBelowBySession.get()).toBe(counts)
  })

  it('clears the jump pill when the visible pane unmounts', () => {
    setThreadAtBottom(false, 'session-a')

    resetPublishedThreadScroll({ paneVisible: true, sessionId: 'session-a' })

    expect(Boolean($threadJumpButtonVisibleBySession.get()['session-a'])).toBe(false)
    expect(Boolean($threadScrolledUpBySession.get()['session-a'])).toBe(false)
  })

  it('does not clear the visible pane when a hidden list unmounts', () => {
    setThreadAtBottom(false, 'session-a')

    resetPublishedThreadScroll({ paneVisible: false, sessionId: 'session-a' })

    expect(Boolean($threadJumpButtonVisibleBySession.get()['session-a'])).toBe(true)
    expect(Boolean($threadScrolledUpBySession.get()['session-a'])).toBe(true)
  })
})

describe('requestScrollToBottom', () => {
  it('routes a scroll request only to its session', () => {
    const sessionA = vi.fn()
    const sessionB = vi.fn()
    const stopA = onScrollToBottomRequest(sessionA, 'session-a')
    const stopB = onScrollToBottomRequest(sessionB, 'session-b')

    requestScrollToBottom('session-b')

    expect(sessionA).not.toHaveBeenCalled()
    expect(sessionB).toHaveBeenCalledOnce()
    stopA()
    stopB()
  })

  it("does not let a late unmount clear a newer session's handler", () => {
    const first = vi.fn()
    const second = vi.fn()
    const stopFirst = onScrollToBottomRequest(first, 'session-a')
    const stopSecond = onScrollToBottomRequest(second, 'session-a')

    stopFirst()
    requestScrollToBottom('session-a')

    expect(first).not.toHaveBeenCalled()
    expect(second).toHaveBeenCalledOnce()
    stopSecond()
  })
})

describe('isOwnThreadScroll', () => {
  const base = { heightChanged: true, loadSettled: false, ownScrollTop: 206, scrollTop: 192, targetTop: 192 }

  it("treats the layout clamping under an in-flight restore as the app's own scroll", () => {
    // The live trace shape: the app applied 206 against a 969px transcript, a same-frame resize
    // clamped the browser to 192 (= the new bottom of 955), and the stale ownScrollTop made the
    // exact-match test call it foreign — cancelling the restore and leaving the reader mid-flight.
    expect(isOwnThreadScroll(base)).toBe(true)
    expect(isOwnThreadScroll({ ...base, scrollTop: 192, ownScrollTop: 192, targetTop: 206 })).toBe(true)
    expect(isOwnThreadScroll({ ...base, ownScrollTop: null, scrollTop: 200, targetTop: 210 })).toBe(true)
  })

  it('still hands over to a real scroll while the restore is landing', () => {
    // Same landing, but nothing resized: this is the reader, not the layout.
    expect(isOwnThreadScroll({ ...base, heightChanged: false, scrollTop: 200 })).toBe(false)
    // Or resized, but the position is nowhere near the target.
    expect(isOwnThreadScroll({ ...base, scrollTop: 100, targetTop: 192 })).toBe(false)
  })

  it('hands over to any deviation once the restore has settled', () => {
    expect(isOwnThreadScroll({ ...base, loadSettled: true, scrollTop: 100, targetTop: 192 })).toBe(false)
  })
})

describe('threadScrollStateFromMetrics', () => {
  const metrics = (fromBottom: number) => ({
    clientHeight: 762,
    scrollHeight: 5000,
    scrollTop: 5000 - 762 - fromBottom
  })

  it("records the follow loop's one-frame lag as the bottom, not a reading position", () => {
    // The lag values seen on live traces while a tool card re-renders under a reader who is following
    // the tail. Recorded as offsets, they came back as a deliberate position just outside the follow
    // zone, so the follow disarmed and the transcript walked away under the reader.
    for (const lag of [0, 1, 16.9, 24.18, 32, 41, 80.09, 96]) {
      expect(threadScrollStateFromMetrics(metrics(lag))).toEqual({ kind: 'bottom' })
    }
  })

  it('still records a position the reader actually stopped at', () => {
    for (const parked of [97, 281, 800, 1500]) {
      expect(threadScrollStateFromMetrics(metrics(parked))).toEqual({ fromBottom: parked, kind: 'offset' })
    }
  })
})

describe('shouldDisarmThreadFollow', () => {
  it('disarms when an armed reader moves the viewport up out of the bottom band', () => {
    const offset = { fromBottom: 800, kind: 'offset' } as const

    expect(shouldDisarmThreadFollow({ armed: true, movedUpPx: -120, next: offset })).toBe(true)
    // Already parked: no second disarm, so a scroll event cannot churn the latch.
    expect(shouldDisarmThreadFollow({ armed: false, movedUpPx: -120, next: offset })).toBe(false)
  })

  it('keeps the follow armed when growth leaves the viewport off the bottom without moving it', () => {
    // A streamed chunk landing while the follow is a frame behind, and the composer clearance
    // growing under a keystroke, both classify `offset` with scrollTop unchanged. The reader did not
    // move, so the follow must stay armed — disarming here is the "it doesn't stay pinned" report.
    const offset = { fromBottom: 800, kind: 'offset' } as const

    expect(shouldDisarmThreadFollow({ armed: true, movedUpPx: 0, next: offset })).toBe(false)
    expect(shouldDisarmThreadFollow({ armed: true, movedUpPx: THREAD_SCROLL_DISARM_EPSILON_PX, next: offset })).toBe(
      false
    )
    // The library's stale-target follow only ever raises scrollTop; it is not the reader either.
    expect(shouldDisarmThreadFollow({ armed: true, movedUpPx: 64, next: offset })).toBe(false)
    // And a move that lands back inside the band never disarms.
    expect(shouldDisarmThreadFollow({ armed: true, movedUpPx: -120, next: { kind: 'bottom' } })).toBe(false)
  })
})

describe('shouldApplyThreadScrollAnchor', () => {
  // A transcript that grew by a prepend from 5000 to 7000, with the reader who was at 800 in it.
  const metrics = (scrollTop: number, scrollHeight = 7000) => ({ clientHeight: 600, scrollHeight, scrollTop })

  it('lands a prepend for the reader it was taken for, adjusted or not', () => {
    const anchor = 5000 - 800

    // The browser already adjusted scrollTop for the prepend: still the same distance from the end.
    expect(shouldApplyThreadScrollAnchor({ anchor, anchorHeight: 5000, metrics: metrics(2800) })).toBe(true)
    // It did not: the reader is still at the scrollTop they had when the anchor was taken.
    expect(shouldApplyThreadScrollAnchor({ anchor, anchorHeight: 5000, metrics: metrics(800) })).toBe(true)
  })

  it('drops an anchor whose reader has moved on', () => {
    expect(shouldApplyThreadScrollAnchor({ anchor: 5000 - 800, anchorHeight: 5000, metrics: metrics(400) })).toBe(false)
    expect(shouldApplyThreadScrollAnchor({ anchor: 5000 - 800, anchorHeight: 5000, metrics: metrics(4000) })).toBe(
      false
    )
  })

  it('keeps a bottom intent for a reader still at the bottom, in either frame', () => {
    // Bottom intent is recorded as the viewport height, so the write is the bottom either way: the
    // reader is either still at the old bottom (4400) or already moved to the new one (6400).
    expect(shouldApplyThreadScrollAnchor({ anchor: 600, anchorHeight: 5000, metrics: metrics(4400) })).toBe(true)
    expect(shouldApplyThreadScrollAnchor({ anchor: 600, anchorHeight: 5000, metrics: metrics(6400) })).toBe(true)
    // A reader 1500px up is neither.
    expect(shouldApplyThreadScrollAnchor({ anchor: 600, anchorHeight: 5000, metrics: metrics(6400 - 1500) })).toBe(
      false
    )
  })

  it('falls back to the live position alone when the capture height is unknown', () => {
    expect(shouldApplyThreadScrollAnchor({ anchor: 3200, anchorHeight: null, metrics: metrics(3800) })).toBe(true)
    expect(shouldApplyThreadScrollAnchor({ anchor: 3200, anchorHeight: null, metrics: metrics(800) })).toBe(false)
  })
})

describe('transcriptUnderfilled', () => {
  // A bottom restore's first-paint slice is under-filled only when the budget
  // left older rows hidden AND the mounted rows do not cover the viewport:
  // otherwise the deferred backfill visibly moves the rows after the mask lifts.
  const CLIENT_H = 600

  it('is true for a short slice with older rows still hidden', () => {
    expect(transcriptUnderfilled(3, 8, 600, 500, CLIENT_H)).toBe(true)
    expect(transcriptUnderfilled(3, 8, 600, CLIENT_H, CLIENT_H)).toBe(true)
    expect(transcriptUnderfilled(3, 8, 600, CLIENT_H + FIRST_PAINT_OVERSCAN_PX - 1, CLIENT_H)).toBe(true)
  })

  it('is false once the slice covers the viewport plus overscan', () => {
    expect(transcriptUnderfilled(3, 32, 600, CLIENT_H + FIRST_PAINT_OVERSCAN_PX, CLIENT_H)).toBe(false)
    expect(transcriptUnderfilled(3, 32, 600, 5000, CLIENT_H)).toBe(false)
  })

  it('is false when nothing is hidden, the page budget is spent, or the pane is hidden', () => {
    expect(transcriptUnderfilled(0, 8, 600, 500, CLIENT_H)).toBe(false)
    expect(transcriptUnderfilled(3, 600, 600, 500, CLIENT_H)).toBe(false)
    expect(transcriptUnderfilled(3, 8, 600, 500, 0)).toBe(false)
  })
})

describe('nextTranscriptFillBudget', () => {
  it('doubles the slice per fill and clamps at the page budget', () => {
    expect(nextTranscriptFillBudget(8, 600)).toBe(16)
    expect(nextTranscriptFillBudget(16, 600)).toBe(32)
    expect(nextTranscriptFillBudget(256, 600)).toBe(512)
    expect(nextTranscriptFillBudget(512, 600)).toBe(600)
    expect(nextTranscriptFillBudget(600, 600)).toBe(600)
  })
})

describe('planThreadSettleStep', () => {
  const step = (over: Partial<Parameters<typeof planThreadSettleStep>[0]> = {}) =>
    planThreadSettleStep({ clamped: false, frame: 1, stableFrames: 0, underfilled: false, ...over })

  it('waits for a confirming stable-height frame', () => {
    expect(step()).toBe('wait')
    expect(step({ frame: 15 })).toBe('wait')
  })

  it('fills a stable but under-filled slice before the mask may lift', () => {
    expect(step({ stableFrames: 1, underfilled: true })).toBe('fill')
    expect(step({ frame: 15, stableFrames: 1, underfilled: true })).toBe('fill')
  })

  it('is done on a stable filled slice, a clamped offset, or past the frame cap', () => {
    expect(step({ stableFrames: 1 })).toBe('done')
    expect(step({ clamped: true })).toBe('done')
    expect(step({ frame: 16, stableFrames: 1, underfilled: true })).toBe('done')
  })
})
