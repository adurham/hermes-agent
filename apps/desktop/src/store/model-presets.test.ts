import { beforeEach, describe, expect, it, vi } from 'vitest'

import { $modelPresets, applyModelPreset, getModelPreset, migratePresets, setModelPreset } from './model-presets'
import {
  $currentFastMode,
  $currentReasoningEffort,
  $currentServiceTier,
  setCurrentFastMode,
  setCurrentReasoningEffort,
  setCurrentServiceTier
} from './session'
import { type SessionTileDelegate, setSessionTileDelegate } from './session-states'

describe('model presets', () => {
  beforeEach(() => {
    $modelPresets.set({})
    setCurrentFastMode(false)
    setCurrentReasoningEffort('')
    setCurrentServiceTier('')
  })

  it('round-trips a preset and merges patches without dropping prior fields', () => {
    setModelPreset('anthropic', 'claude-opus-4-8', { effort: 'high' })
    setModelPreset('anthropic', 'claude-opus-4-8', { fast: true })

    expect(getModelPreset('anthropic', 'claude-opus-4-8')).toEqual({
      effort: 'high',
      fast: true,
      serviceTier: 'priority'
    })
  })

  it('returns an empty preset for unknown models', () => {
    expect(getModelPreset('x', 'y')).toEqual({})
  })

  it('keeps Ultrafast distinct and a later legacy Fast edit selects priority', async () => {
    const calls: unknown[] = []

    const request = async <T>(method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params })

      return {} as T
    }

    setModelPreset('openai-codex', 'gpt-6-astra', { serviceTier: 'ultrafast', effort: 'ultra' })
    await applyModelPreset(getModelPreset('openai-codex', 'gpt-6-astra'), {
      failMessage: 'failed',
      request,
      sessionId: 'session-a'
    })
    expect($currentServiceTier.get()).toBe('ultrafast')
    expect(calls).toContainEqual({
      method: 'config.set',
      params: { key: 'fast', session_id: 'session-a', value: 'ultrafast' }
    })
    setModelPreset('openai-codex', 'gpt-6-astra', { fast: true })
    expect(getModelPreset('openai-codex', 'gpt-6-astra')).toEqual({
      effort: 'ultra',
      fast: true,
      serviceTier: 'priority'
    })
    await applyModelPreset({ serviceTier: 'normal' }, { failMessage: 'failed', request, sessionId: null })
    expect($currentServiceTier.get()).toBe('normal')
    expect($currentFastMode.get()).toBe(false)
  })

  it('pushes only the provided dimensions to the gateway', async () => {
    const calls: { method: string; params?: Record<string, unknown> }[] = []

    const request = async <T>(method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params })

      return {} as T
    }

    await applyModelPreset({ effort: 'high' }, { failMessage: 'x', request, sessionId: 's1' })
    await applyModelPreset({}, { failMessage: 'x', request, sessionId: 's1' })

    expect(calls).toEqual([{ method: 'config.set', params: { key: 'reasoning', session_id: 's1', value: 'high' } }])
  })

  it('applies a fresh-draft preset locally without mutating gateway config', async () => {
    const calls: { method: string; params?: Record<string, unknown> }[] = []

    const request = async <T>(method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params })

      return {} as T
    }

    await applyModelPreset({ effort: 'high', fast: true }, { failMessage: 'x', request, sessionId: null })

    expect($currentReasoningEffort.get()).toBe('high')
    expect($currentFastMode.get()).toBe(true)
    expect(calls).toEqual([])
  })

  it('does not paint globals or session slice when isCurrent is already false', async () => {
    const calls: unknown[] = []

    const request = async <T>(method: string, params?: Record<string, unknown>) => {
      calls.push({ method, params })

      return {} as T
    }

    const updateSession = vi.fn()
    setSessionTileDelegate({ updateSession } as unknown as SessionTileDelegate)

    try {
      setCurrentReasoningEffort('high')
      setCurrentFastMode(false)
      setCurrentServiceTier('normal')

      await applyModelPreset(
        { effort: 'low', fast: true, serviceTier: 'priority' },
        {
          failMessage: 'x',
          isCurrent: () => false,
          request,
          sessionId: 's1'
        }
      )

      expect($currentReasoningEffort.get()).toBe('high')
      expect($currentFastMode.get()).toBe(false)
      expect($currentServiceTier.get()).toBe('normal')
      expect(updateSession).not.toHaveBeenCalled()
      expect(calls).toEqual([])
    } finally {
      setSessionTileDelegate(null as unknown as SessionTileDelegate)
    }
  })
})

describe('ollama-cloud preset migration', () => {
  it('rewrites levels that wire never had, and leaves every other provider alone', () => {
    const migrated = migratePresets({
      'anthropic::claude-sonnet-5': { effort: 'xhigh' },
      'ollama-cloud::deepseek-v4.1-flash:1017': { effort: 'ultra', serviceTier: 'normal' },
      'ollama-cloud-team::kimi-k3': { effort: 'xhigh' },
      'ollama-cloud::glm-5.3': { effort: 'high' }
    })

    // ultra (Hermes-internal) and xhigh (not a level on that endpoint) both land on max,
    // which is what the route actually runs; a real level is untouched.
    expect(migrated['ollama-cloud::deepseek-v4.1-flash:1017']).toEqual({ effort: 'max', serviceTier: 'normal' })
    expect(migrated['ollama-cloud-team::kimi-k3']).toEqual({ effort: 'max' })
    expect(migrated['ollama-cloud::glm-5.3']).toEqual({ effort: 'high' })
    // Another provider's xhigh is a real level there: never migrated.
    expect(migrated['anthropic::claude-sonnet-5']).toEqual({ effort: 'xhigh' })
  })
})
