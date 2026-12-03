import { atom } from 'nanostores'

import { migrateOllamaCloudEffort } from '@/lib/reasoning-effort'
import { persistString, storedString } from '@/lib/storage'

import { notifyError } from './notifications'
import {
  $activeSessionId,
  $currentFastMode,
  $currentReasoningEffort,
  $currentServiceTier,
  setCurrentFastMode,
  setCurrentReasoningEffort,
  setCurrentServiceTier
} from './session'
import { $sessionStates, sessionTileDelegate } from './session-states'

const STORAGE_KEY = 'hermes.desktop.model-presets'
const pendingWrites = new Map<string, Promise<unknown>>()
const confirmedValues = new Map<string, string>()

/** Preset writes refused only because the session was mid-turn. The gateway parks a model pick for
 *  exactly that reason, so the effort/fast that belongs to the pick waits with it and is re-sent on
 *  the session's next idle edge — never surfaced as an error the user can do nothing about. */
const parkedPresetWrites = new Map<string, () => Promise<void>>()
let parkedWatcherInstalled = false

function isBusyRefusal(err: unknown): boolean {
  return /session_busy|session busy/i.test(err instanceof Error ? err.message : String(err))
}

const sessionIdOf = (parkedKey: string) => parkedKey.slice(0, parkedKey.lastIndexOf('::'))

function parkPresetWrite(key: string, retry: () => Promise<void>): void {
  parkedPresetWrites.set(key, retry)

  if (parkedWatcherInstalled) {
    return
  }

  parkedWatcherInstalled = true
  $sessionStates.listen(states => {
    for (const [parkedKey, attempt] of [...parkedPresetWrites]) {
      // Only a session we can SEE going idle releases the write: an unknown state (a tab that is
      // not open here) must not fire the retry on every unrelated state change.
      const state = states[sessionIdOf(parkedKey)]

      if (state && !state.busy) {
        parkedPresetWrites.delete(parkedKey)
        void attempt()
      }
    }
  })
}

/** Per-model reasoning/fast preset, remembered globally across sessions and
 *  re-applied to the session whenever that model is selected. Unset dimensions
 *  fall back to the Hermes default (medium effort, no fast). */
export interface ModelPreset {
  effort?: string
  fast?: boolean
  serviceTier?: string
}

export const modelPresetServiceTier = ({ fast, serviceTier }: ModelPreset): string | undefined =>
  serviceTier ?? (fast === undefined ? undefined : fast ? 'priority' : 'normal')

type RequestGateway = <T>(method: string, params?: Record<string, unknown>) => Promise<T>

/** Stable `provider::model` key (matches the visibility-store format). */
export const modelPresetKey = (provider: string, model: string): string => `${provider}::${model}`



/** Rewrite presets saved before the Ollama Cloud picker declared its vocabulary.
 *
 *  A preset outranks the profile default on every new session, so a chat seeded from one
 *  showed `Ultra` (or `XHigh`) for a route whose menu now offers only low/medium/high/max —
 *  a level that route cannot run. One-way migration: once rewritten, nothing recreates
 *  `ultra` there, because the menu cannot offer it. */
export function migratePresets(presets: Record<string, ModelPreset>): Record<string, ModelPreset> {
  let changed = false
  const next: Record<string, ModelPreset> = {}

  for (const [key, preset] of Object.entries(presets)) {
    const provider = key.includes('::') ? key.slice(0, key.indexOf('::')) : ''
    const mapped = preset?.effort ? migrateOllamaCloudEffort(provider, preset.effort) : undefined

    next[key] = mapped && mapped !== preset.effort ? { ...preset, effort: mapped } : preset

    if (mapped && mapped !== preset.effort) {
      changed = true
    }
  }

  if (changed) {
    persistString(STORAGE_KEY, JSON.stringify(next))
  }

  return next
}

function load(): Record<string, ModelPreset> {
  const raw = storedString(STORAGE_KEY)

  if (!raw) {
    return {}
  }

  try {
    const parsed = JSON.parse(raw)

    return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
      ? migratePresets(parsed as Record<string, ModelPreset>)
      : {}
  } catch {
    return {}
  }
}

export const $modelPresets = atom<Record<string, ModelPreset>>(load())

export function getModelPreset(provider: string, model: string): ModelPreset {
  return $modelPresets.get()[modelPresetKey(provider, model)] ?? {}
}

/** Merge a partial preset for one model and persist. */
export function setModelPreset(provider: string, model: string, patch: ModelPreset): void {
  const key = modelPresetKey(provider, model)
  const tier = modelPresetServiceTier(patch)

  const next = {
    ...$modelPresets.get(),
    [key]: {
      ...$modelPresets.get()[key],
      ...patch,
      ...(tier !== undefined ? { serviceTier: tier, fast: tier !== 'normal' } : {})
    }
  }

  $modelPresets.set(next)
  persistString(STORAGE_KEY, JSON.stringify(next))
}

function rollbackPresetDimension(
  dimension: 'effort' | 'speed',
  confirmed: ModelPreset,
  attempted: { effort?: string; tier?: string },
  scope: { oldOwner: null | string; primary: boolean; sessionId: null | string }
): void {
  if (scope.primary && $activeSessionId.get() === scope.oldOwner) {
    if (dimension === 'effort' && $currentReasoningEffort.get() === attempted.effort) {
      setCurrentReasoningEffort(confirmed.effort ?? '')
    } else if (dimension === 'speed' && $currentServiceTier.get() === attempted.tier) {
      setCurrentFastMode(confirmed.fast ?? false)
      setCurrentServiceTier(confirmed.serviceTier ?? '')
    }
  }

  if (scope.sessionId && (!scope.primary || $activeSessionId.get() === scope.oldOwner)) {
    sessionTileDelegate()?.updateSession(scope.sessionId, state => {
      if (dimension === 'effort' && state.reasoningEffort === attempted.effort) {
        return { ...state, reasoningEffort: confirmed.effort ?? '', reasoningEffortWire: '' }
      }

      if (dimension === 'speed' && state.serviceTier === attempted.tier) {
        return { ...state, fast: confirmed.fast ?? false, serviceTier: confirmed.serviceTier ?? '' }
      }

      return state
    })
  }
}

/** Apply a model's preset to the composer, then push it to a live session.
 *  `undefined` skips that dimension; values are capability-gated upstream.
 *  Without a session the local draft still needs the preset, but must not call
 *  `config.set`: that falls back to persistent profile config when no session
 *  matches and would rewrite the user's defaults.
 *
 *  `primary: false` scopes the optimistic write to the tile's session slice —
 *  a tile's picker must not clobber the primary composer's effort/fast. */
export async function applyModelPreset(
  preset: ModelPreset,
  ctx: {
    failMessage: string
    primary?: boolean
    request: RequestGateway
    sessionId: null | string
    isCurrent?: (dimension: 'effort' | 'speed') => boolean
    scope?: string
    onFailure?: (dimension: 'effort' | 'speed', confirmed: ModelPreset) => void
  }
): Promise<void> {
  const { effort } = preset
  const tier = modelPresetServiceTier(preset)
  const fast = tier === undefined ? undefined : tier !== 'normal'
  const primary = ctx.primary ?? true
  const oldOwner = $activeSessionId.get()
  const slice = $sessionStates.get()[ctx.sessionId ?? '']

  const previous =
    primary && !slice
      ? { effort: $currentReasoningEffort.get(), fast: $currentFastMode.get(), serviceTier: $currentServiceTier.get() }
      : {
          effort: $sessionStates.get()[ctx.sessionId ?? '']?.reasoningEffort,
          fast: $sessionStates.get()[ctx.sessionId ?? '']?.fast,
          serviceTier: $sessionStates.get()[ctx.sessionId ?? '']?.serviceTier
        }

  const writeKey = (dimension: string) => `${ctx.scope ?? ''}::${ctx.sessionId}::${dimension}`
  const applyEffort = effort !== undefined && ctx.isCurrent?.('effort') !== false
  const applySpeed = fast !== undefined && ctx.isCurrent?.('speed') !== false

  if (primary) {
    if (applyEffort) {
      setCurrentReasoningEffort(effort)
    }

    if (applySpeed) {
      setCurrentFastMode(fast)
      setCurrentServiceTier(tier!)
    }
  }

  if (ctx.sessionId && (applyEffort || applySpeed)) {
    sessionTileDelegate()?.updateSession(ctx.sessionId, state => ({
      ...state,
      // Like setCurrentReasoningEffort: the wire level belongs to the previous
      // effort, so it stays unknown until the next session.info re-stamps it.
      ...(applyEffort ? { reasoningEffort: effort, reasoningEffortWire: '' } : {}),
      ...(applySpeed ? { fast, serviceTier: tier! } : {})
    }))
  }

  if (!ctx.sessionId) {
    return
  }

  // Each dimension has its own write/failure: an effort error must not skip
  // the speed request. A late failure cannot undo a newer edit or chat.
  await Promise.all(
    (
      [
        ['effort', applyEffort ? effort : undefined],
        ['speed', applySpeed ? tier : undefined]
      ] as const
    ).map(async ([dimension, value]) => {
      if (value === undefined) {
        return
      }

      const key = writeKey(dimension)
      const preceding = pendingWrites.get(key)

      if (!preceding) {
        confirmedValues.set(
          key,
          dimension === 'effort'
            ? (previous.effort ?? '')
            : previous.serviceTier || (previous.fast ? 'priority' : 'normal')
        )
      }

      let write: Promise<void> | undefined

      try {
        write = Promise.resolve(preceding)
          .catch(() => {})
          .then(async () => {
            if (ctx.isCurrent?.(dimension) === false) {
              return
            }

            await ctx.request('config.set', {
              key: dimension === 'effort' ? 'reasoning' : 'fast',
              session_id: ctx.sessionId,
              value: dimension === 'speed' && value === 'priority' ? 'fast' : value
            })
            confirmedValues.set(key, value)
          })

        pendingWrites.set(key, write)

        await write
      } catch (err) {
        if (isBusyRefusal(err)) {
          // A pick on this session was parked for the next turn for the same reason: hold this
          // dimension with it instead of rolling the composer back under an error toast.
          const parkedKey = `${ctx.sessionId}::${dimension}`

          const attempt = async (): Promise<void> => {
            try {
              await ctx.request('config.set', {
                key: dimension === 'effort' ? 'reasoning' : 'fast',
                session_id: ctx.sessionId,
                value: dimension === 'speed' && value === 'priority' ? 'fast' : value
              })
              confirmedValues.set(key, value)
            } catch (retryErr) {
              if (isBusyRefusal(retryErr)) {
                parkPresetWrite(parkedKey, attempt)
              } else {
                notifyError(retryErr, ctx.failMessage)
              }
            }
          }

          console.error('[model-preset] parked until the turn ends', { dimension, sessionId: ctx.sessionId })
          parkPresetWrite(parkedKey, attempt)

          return
        }

        const confirmedValue = confirmedValues.get(writeKey(dimension)) ?? ''

        const confirmed: ModelPreset =
          dimension === 'effort'
            ? { effort: confirmedValue }
            : { serviceTier: confirmedValue || 'normal', fast: !!confirmedValue && confirmedValue !== 'normal' }

        ctx.onFailure?.(dimension, confirmed)

        if (ctx.isCurrent?.(dimension) ?? true) {
          rollbackPresetDimension(
            dimension,
            confirmed,
            { effort, tier },
            { oldOwner, primary, sessionId: ctx.sessionId }
          )
        }

        console.error('[model-preset] write failed', {
          dimension,
          key: dimension === 'effort' ? 'reasoning' : 'fast',
          sessionId: ctx.sessionId,
          message: err instanceof Error ? err.message : String(err)
        })
        notifyError(err, ctx.failMessage)
      } finally {
        // Rollback must read the last confirmed value before the final writer
        // releases the chain. Draft/skipped writes never enter these maps.
        if (pendingWrites.get(key) === write) {
          pendingWrites.delete(key)
          confirmedValues.delete(key)
        }
      }
    })
  )
}
