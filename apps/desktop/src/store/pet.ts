import { atom, computed } from 'nanostores'

import { PRIMARY_SESSION_VIEW } from '@/app/chat/session-view'
import { persistBoolean, storedBoolean } from '@/lib/storage'
import { $activeGatewayProfile, normalizeProfileKey } from '@/store/profile'

/**
 * Petdex mascot state for the desktop floating pet.
 *
 * The spritesheet payload comes from the gateway `pet.info` RPC (shared with
 * the TUI). The animation *state* is derived here from the same activity
 * signals the chat already tracks, mirroring the priority order documented in
 * `agent/pet/state.py` so the Python and TS surfaces never drift.
 */

export type PetState = 'idle' | 'wave' | 'run' | 'failed' | 'review' | 'jump' | 'waiting'

export interface PetInfo {
  enabled: boolean
  slug?: string
  displayName?: string
  mime?: string
  spritesheetBase64?: string
  // Stable sheet revision (`mtime_ns:size`) from the gateway; lets the desktop
  // skip full sprite payload refreshes when the active pet hasn't changed.
  spritesheetRevision?: string
  frameW?: number
  frameH?: number
  framesPerState?: number
  // Real (padding-trimmed) frame count per state row, from the engine. Lets the
  // canvas step only frames that exist instead of a fixed framesPerState, which
  // would animate into the transparent padding of ragged sheets (blank flash).
  framesByState?: Record<string, number>
  // Concrete Codex row counts (e.g. running-right may have 8 frames even though
  // the Hermes "run" activity state uses the in-place running row).
  framesByRow?: Record<string, number>
  loopMs?: number
  scale?: number
  stateRows?: string[]
}

export interface PetInfoMeta {
  enabled: boolean
  slug?: string
  displayName?: string
  scale?: number
  spritesheetRevision?: string
}

export function hasPetSpriteForMeta(info: PetInfo, meta: PetInfoMeta): boolean {
  return (
    meta.enabled &&
    info.enabled &&
    Boolean(info.spritesheetBase64) &&
    info.slug === meta.slug &&
    Boolean(info.spritesheetRevision) &&
    info.spritesheetRevision === meta.spritesheetRevision
  )
}

export function mergePetInfoMeta(info: PetInfo, meta: PetInfoMeta): PetInfo {
  if (!meta.enabled) {
    return info.enabled ? { enabled: false } : info
  }

  // Fast-path: nothing changed — return the same reference so callers can
  // skip the store update (nanostores fires on .set() regardless of deep
  // equality; returning `info` avoids a redundant re-render on every poll).
  if (
    info.enabled &&
    info.slug === meta.slug &&
    info.displayName === meta.displayName &&
    info.scale === meta.scale &&
    info.spritesheetRevision === meta.spritesheetRevision
  ) {
    return info
  }

  return {
    ...info,
    enabled: true,
    slug: meta.slug,
    displayName: meta.displayName,
    scale: meta.scale,
    spritesheetRevision: meta.spritesheetRevision
  }
}

export interface PetActivity {
  busy?: boolean
  awaitingInput?: boolean
  toolRunning?: boolean
  reasoning?: boolean
  error?: boolean
  justCompleted?: boolean
  celebrate?: boolean
}

/**
 * Resolve the animation state from coarse activity signals.
 *
 * Priority (highest first) mirrors `agent.pet.state.derive_pet_state`:
 * error → celebrate → justCompleted → awaitingInput → toolRunning → reasoning →
 * busy → idle. `awaitingInput` (a clarify/approval blocking on the user) outranks
 * the in-flight signals because the turn is paused on you, not working.
 */
export function derivePetState(activity: PetActivity): PetState {
  if (activity.error) {
    return 'failed'
  }

  if (activity.celebrate) {
    return 'jump'
  }

  if (activity.justCompleted) {
    return 'wave'
  }

  if (activity.awaitingInput) {
    return 'waiting'
  }

  if (activity.toolRunning) {
    return 'run'
  }

  if (activity.reasoning) {
    return 'review'
  }

  if (activity.busy) {
    return 'run'
  }

  return 'idle'
}

export const $petInfo = atom<PetInfo>({ enabled: false })
export const $petActivity = atom<PetActivity>({})

/** Pet installed + enabled with a loaded spritesheet (ready to show/react). */
export const $petActive = computed($petInfo, info => info.enabled && Boolean(info.spritesheetBase64))

/**
 * Profile the pet RPCs should resolve against. Pets are per-profile — the active
 * pet (`display.pet.*`) and the installed sprites live under each profile's
 * HERMES_HOME — so every pet RPC carries this. The gateway no-ops it for the
 * launch profile (own-profile backends already resolve it) and rebinds for any
 * other profile, which is what makes per-profile pets work in app-global remote
 * mode (one backend serving every profile).
 */
export function petProfile(): string {
  return normalizeProfileKey($activeGatewayProfile.get())
}

/**
 * Pet-local "you have a new message" flag, surfaced as the overlay's mail icon.
 * Deliberately not real unread tracking: it flips on when a turn finishes while
 * the app isn't focused, and off when the user opens the app via the mail icon
 * (or returns to the window). No persistence — it's a glance hint, not state.
 */
export const $petUnread = atom(false)
export const markPetUnread = () => $petUnread.set(true)
export const clearPetUnread = () => $petUnread.set(false)

/** Steady activity flags (toolRunning / reasoning) set + cleared by the stream.
 *
 * The reasoning/tool flags are re-asserted on EVERY delta of those streams
 * (dozens per second). Spreading into a fresh object each time notified every
 * pet subscriber — and made `useStore($petActivity)` re-render the overlay —
 * even though the flag it reads was already set. Only publish a genuinely
 * changed value.
 */
export const setPetActivity = (next: Partial<PetActivity>) => {
  const current = $petActivity.get()

  for (const key in next) {
    if (current[key as keyof PetActivity] !== next[key as keyof PetActivity]) {
      $petActivity.set({ ...current, ...next })

      return
    }
  }
}

let flashTimer: ReturnType<typeof setTimeout> | undefined

/**
 * Monotonic nonce, bumped every time a `celebrate` beat is requested via
 * {@link flashPetActivity} — including repeat requests while a previous
 * celebrate beat is still decaying. This exists because `$petState` is a
 * `computed` atom: nanostores' `atom.set()` only notifies listeners when the
 * VALUE changes, and `derivePetState()` still resolves to the same string
 * `'jump'` on a repeat celebrate (e.g. clicking the pet again before the
 * first beat's 1.6s decay finishes) — so `$petState` silently no-ops and any
 * effect keyed on a `!== 'jump'` → `'jump'` transition never re-fires.
 * Consumers that need to replay a one-shot effect (the jump bob) on every
 * celebrate request, not just the first, should listen to this instead of
 * (or alongside) `$petState`.
 */
export const $petJumpBeat = atom<number>(0)
export const triggerPetJumpBeat = () => $petJumpBeat.set($petJumpBeat.get() + 1)

/**
 * Fires ONLY when a turn genuinely finishes (the gateway's completion
 * event), never by petting/clicking the mascot — which also drives the
 * shared `celebrate`/`jump` pose via {@link flashPetActivity} and would
 * otherwise be indistinguishable from a real completion to any consumer
 * keyed off `$petState`/`$petRealState` alone. `seq` lets a listener detect
 * "another completion happened" even when `context` repeats; `context` is a
 * short summary of what just finished (e.g. the assistant's final reply
 * text), used to ask an optional LLM-generated pet line for something
 * genuinely relevant instead of only ever picking from the static pool.
 */
export interface PetTurnCompletedBeat {
  seq: number
  context: string
}
export const $petTurnCompletedBeat = atom<PetTurnCompletedBeat>({ seq: 0, context: '' })
export const triggerPetTurnCompleted = (context = '') =>
  $petTurnCompletedBeat.set({ seq: $petTurnCompletedBeat.get().seq + 1, context })

/** Fire a transient reaction beat (error / celebrate / justCompleted) that
 *  decays back to the steady state after `ms`.
 *
 *  Each beat first clears its siblings so a stale one can't win the priority
 *  race: without this, a completion beat (`celebrate`) would merge on top of a
 *  lingering `error`, and `derivePetState` checks `error` first — so a clean
 *  finish would render the sad/failed pose. */
export const flashPetActivity = (next: Partial<PetActivity>, ms = 1600) => {
  setPetActivity({ celebrate: false, error: false, justCompleted: false, ...next })

  if (next.celebrate) {
    triggerPetJumpBeat()
  }

  clearTimeout(flashTimer)
  flashTimer = setTimeout(() => setPetActivity({ celebrate: false, error: false, justCompleted: false }), ms)
}

export const setPetInfo = (info: PetInfo) => $petInfo.set(info)

/**
 * Resolve the live activity state from the dedicated activity atom, falling back
 * to the primary session view's turn-busy so the pet reacts out of the box.
 *
 * `awaitingInput` (a clarify/approval blocking on the user) is an explicit flag
 * on `$petActivity` — set by the controller from `$attentionSessionIds` and
 * mirrored to the pop-out overlay through the same atom, so both surfaces agree
 * without the overlay needing the session list.
 */
function deriveLivePetState(activity: PetActivity, busy: boolean): PetState {
  const live = activity.busy ?? busy

  return derivePetState({
    busy: live,
    awaitingInput: activity.awaitingInput,
    // Steady flags only count mid-turn — ignore stale ones once at rest so an
    // interrupted turn can't pin the pet on `run`/`review`.
    toolRunning: live && activity.toolRunning,
    reasoning: live && activity.reasoning,
    error: activity.error,
    justCompleted: activity.justCompleted,
    celebrate: activity.celebrate
  })
}

/**
 * Opt-in: let the floating mascot wander around the window on its own while
 * idle. Pure desktop-client behavior (no agent/config dependency), so it lives
 * in localStorage like the pet's drag position — per-device, not per-profile.
 */
const ROAM_KEY = 'hermes.desktop.pet-roam.v1'
export const $petRoam = atom<boolean>(storedBoolean(ROAM_KEY, false))

export const setPetRoam = (on: boolean) => {
  $petRoam.set(on)
  persistBoolean(ROAM_KEY, on)
}

/**
 * The pose the roam loop is currently driving: `run` while walking a surface,
 * `jump` while hopping/falling between surfaces, or `null` at rest. Surfaced
 * through `$petState` (below) so the canvas animates the wander without any prop
 * change or re-render — it already subscribes to `$petState`.
 */
export const $petMotion = atom<PetState | null>(null)

/**
 * True while the roam loop is physically moving the pet's `top` between
 * ledges (spring-up hop or fall), false otherwise — including while a
 * *stationary* jump pose plays (idle fidget, click-to-pet, turn-end
 * celebrate). `$petMotion`/`$petState` alone can't make this distinction:
 * the idle fidget writes `jump` onto the very same `$petMotion` channel the
 * roam loop's hop uses (see `floating-pet.tsx`'s fidget effect), so
 * `petState === 'jump'` is true in both cases. Consumers that want to play a
 * vertical "hop in place" animation for the stationary case must skip it
 * while this is true — the roam loop is already moving the DOM node itself,
 * and a second, independent vertical animation on top would fight it.
 */
export const $petRoamAirborne = atom<boolean>(false)

/**
 * True while the roam loop is in a deliberate resting/loafing beat (settled,
 * waiting out its next `planNext()` decision) — false while it's actively
 * walking or hopping, AND false whenever roam isn't running at all (opted
 * out, agent grabbed a distinct attention pose, popped-out overlay, or the
 * generate-flow preview, none of which mount `usePetRoam`).
 *
 * Exists to fix a real bug: `$petState` intentionally lets a busy pose (e.g.
 * `toolRunning` -> `run`) win over the roam pose so a stride mid-tool-call
 * reads as alive. But `$petMotion` alone can't tell "roam paused because it
 * hit a wall/settled" apart from "roam was never enabled" — both read as
 * `motion === null`. Without this signal, a pet that strolls into a wall
 * while the agent is STILL busy freezes in place while `$petState` keeps
 * forcing the running pose, since the busy check never sees that roam tried
 * to stop. The legs keep cycling against a wall the pet has already stopped
 * walking into. `$petRoamPaused` lets `$petState` show `idle` for exactly
 * that beat, without regressing the busy `run` pose for anyone with roam
 * disabled (where this atom is simply always false).
 */
export const $petRoamPaused = atom<boolean>(false)

/**
 * Horizontal travel direction while roaming: -1 left, 1 right, 0 not walking.
 * The floating pet maps this to the directional run row + mirror, keeping the
 * wander loop free of sprite-row knowledge.
 */
export const $petRoamDir = atom<-1 | 0 | 1>(0)

/**
 * Whether the agent-driven state is at rest (plain `idle`). The idle-fidget
 * effect gates on this — never on `$petState` itself, which would feed back
 * on its own `$petMotion`-driven pose.
 */
// Turn-busy comes from the active runtime's own slice (`$primaryBusy` in
// session-view.tsx explains why the global `$busy` mirror can't be trusted:
// #84434 / #84438). The pop-out overlay push reads the same atom so both
// surfaces derive the pose from one signal.
export const $petAtRest = computed(
  [$petActivity, PRIMARY_SESSION_VIEW.$busy],
  (activity, busy): boolean => deriveLivePetState(activity, busy) === 'idle'
)

/**
 * Whether the roam loop should be allowed to keep pacing right now. Broader
 * than `$petAtRest`: ordinary work (`run`/`review`) doesn't freeze the pet —
 * "thinking" or "running a tool" is exactly when idle pacing reads as most
 * alive, and those states already render with the same running-leg rows the
 * walk animation uses, so a stride mid-tool-call looks identical to a
 * stride at idle. Only the states meant to grab the user's attention with a
 * DISTINCT, stationary pose (`failed`, `waiting`, `wave`, `jump`) pause the
 * wander — `usePetRoam`'s `enabled` flipping false decays `$petRoamDir` to 0
 * within a frame, which is what actually stops `PetSprite`'s `rowOverride`
 * from masking that pose (see `roamWalkRow`: no override once dir is 0).
 */
export const $petCanRoam = computed([$petActivity, PRIMARY_SESSION_VIEW.$busy], (activity, busy): boolean => {
  const state = deriveLivePetState(activity, busy)

  return state === 'idle' || state === 'run' || state === 'review'
})

/**
 * The live pet state. Activity always wins; only when the agent is at rest does
 * a roam pose (walking → `run`, hopping → `jump`) show through, so the wander
 * reads as deliberate movement.
 *
 * One deliberate exception: a busy `run` pose still yields to `idle` when the
 * roam loop has JUST settled into a paused/loafing beat (`$petRoamPaused`) —
 * e.g. it strolled into a wall and stopped. Without this, a pet that's
 * physically stationary (roam correctly stopped moving it) would keep
 * playing the running-leg frames forever because the busy signal alone can't
 * tell "still working" apart from "roam has nothing to show right now."
 * `$petRoamPaused` is false whenever roam isn't running at all, so a
 * roam-disabled pet's busy pose is completely unaffected.
 */
export const $petState = computed(
  [$petActivity, PRIMARY_SESSION_VIEW.$busy, $petMotion, $petRoamPaused],
  (activity, busy, motion, roamPaused): PetState => {
    const base = deriveLivePetState(activity, busy)

    if (base === 'idle') {
      return motion ?? base
    }

    if (base === 'run' && motion === null && roamPaused) {
      return 'idle'
    }

    return base
  }
)

/**
 * Real agent-activity state, ignoring any roam/fidget pose. `$petState` is
 * the right thing to feed the SPRITE (roaming should read as movement), but
 * it is the WRONG thing to feed a status readout like `PetBubble`: the roam
 * loop's own `run`/`jump` motion is indistinguishable from genuine tool
 * activity once merged into `$petState`, so a wandering-but-idle pet would
 * show a "working…" bubble for a walk that isn't work. Consumers that show
 * agent-status TEXT (not just the sprite pose) should read this instead.
 */
export const $petRealState = computed([$petActivity, PRIMARY_SESSION_VIEW.$busy], deriveLivePetState)
