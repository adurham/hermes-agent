/**
 * Fork: width of the global nav's collapsed icon strip (`desktop.nav_rail_width`).
 *
 * Upstream pins the strip at 80px so the native macOS traffic-light cluster (58px seated from
 * x = 11) sits centred in it, which leaves ~20px of bare rail either side of the 40px button and
 * ~30px either side of the glyph itself — the dead space the owner asked to remove. The config
 * value narrows the rail's column (`--portal-rail-width`, painted by the nav's own layout effect)
 * and the main process keeps the traffic lights centred in it (electron/nav-rail-width.ts repeats
 * the same geometry for the native window).
 *
 * Every consumer of the collapsed width must read `$navRailWidth` at call time and never cache
 * it: the config lands after the first render, and a width baked into a module constant would
 * keep the drag/collapse maths and the painted rail disagreeing.
 */
import { Codecs, persistentAtom } from '@/lib/persisted'
import { setChatFontFamilyFromConfig } from '@/themes/chat-font'

/** The fork's 64px strip (config_defaults.py ships the same number): what the rail keeps when the
 *  config says nothing. Upstream's 80px, centred on the lights with 20px either side, is one
 *  `hermes config set desktop.nav_rail_width 80` away. */
export const NAV_RAIL_DEFAULT_WIDTH = 64
/** 58px of macOS traffic lights plus a 2px margin either side; below this the lights spill off
 *  the rail and onto the panel beside it. */
export const NAV_RAIL_MIN_WIDTH = 62
/** Past 80 the strip stops being an icon rail; the expanded sidebar is the wide form. */
export const NAV_RAIL_MAX_WIDTH = 112

function numericWidth(value: unknown): number | null {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : null
  }

  if (typeof value !== 'string' || value.trim() === '') {
    return null
  }

  const parsed = Number(value)

  return Number.isFinite(parsed) ? parsed : null
}

/** config.yaml hands back whatever the user wrote; anything unusable falls back to upstream. */
export function clampNavRailWidth(value: unknown): number {
  const width = numericWidth(value)

  if (width === null) {
    return NAV_RAIL_DEFAULT_WIDTH
  }

  return Math.round(Math.min(NAV_RAIL_MAX_WIDTH, Math.max(NAV_RAIL_MIN_WIDTH, width)))
}

/** Remembered so the first paint after a restart already has the configured strip: the config
 *  reply lands a beat after the window mounts, and a 80→64 snap would relayout the workspace once. */
export const $navRailWidth = persistentAtom<number>(
  'hermes.desktop.navRailWidth.v1',
  NAV_RAIL_DEFAULT_WIDTH,
  Codecs.json<number>(clampNavRailWidth)
)

/** config.yaml is authoritative: it overwrites whatever the last run remembered. */
export function setNavRailWidthFromConfig(value: unknown): void {
  $navRailWidth.set(clampNavRailWidth(value))
}

export interface DesktopChromeConfig {
  font_family?: unknown
  nav_rail_width?: unknown
}

/** The desktop config the renderer's chrome owns: the face chat draws in, and the rail's width. */
export function applyDesktopChromeConfig(desktop: DesktopChromeConfig | undefined): void {
  setChatFontFamilyFromConfig(desktop?.font_family as string | undefined)
  setNavRailWidthFromConfig(desktop?.nav_rail_width)
}
