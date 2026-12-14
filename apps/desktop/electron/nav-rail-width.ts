// Fork: `desktop.nav_rail_width` — the width of the renderer's collapsed global nav rail.
//
// The rail (apps/desktop/src/app/chat/sidebar/simplified-global-nav.tsx, store/nav-rail-width.ts)
// paints its column from this value; the native macOS traffic-light cluster is seated inside that
// same column, so main has to know the number too or the lights hang off a narrowed rail. Read
// once, before the first window, from the same config.yaml text as the launch keys (same narrow
// shape as desktop-ssh-budgets.ts: two-space-indented under a top-level `desktop:`), because a
// packaged app opened from the Dock never sees `hermes desktop`'s argv or its env bridge.

/** The fork's 64px strip (config_defaults.py ships the same number). Upstream's 80px keeps the
 *  58px cluster at x = 11; a fork install with no key must seat the lights for 64 instead. */
export const NAV_RAIL_DEFAULT_WIDTH = 64
/** 58px of lights plus 2px either side; narrower than this and a light hangs over the panel. */
export const NAV_RAIL_MIN_WIDTH = 62
/** Past this the strip stops being an icon rail; the expanded sidebar is the wide form. */
export const NAV_RAIL_MAX_WIDTH = 112
/** Ink width of the macOS cluster (red..green), the number the 80px rail was chosen around. */
export const MACOS_TRAFFIC_LIGHTS_WIDTH = 58

let navRailWidth = NAV_RAIL_DEFAULT_WIDTH

/** The rail's collapsed width right now, for anything that has to sit inside it. */
export function navRailWidthPx(): number {
  return navRailWidth
}

/** Bare space the cluster keeps on each side of the rail. Upstream's 80px rail seated the 58px cluster
 *  at 11, i.e. 58 + 2 x 11; the fork keeps that symmetry rather than the old 3-left/8-right split. */
export const TRAFFIC_LIGHT_MARGIN = 8

/** macOS draws each button's circle 0.75pt inside its frame, so the visible cluster runs from
 *  `seat + 0.75` to `seat + 58.75`. Seat and reserve both compensate for it, or the red light gains
 *  1.5pt the green does not have and the owner reads the cluster as pushed to the right. */
export const TRAFFIC_LIGHT_INK_INSET = 0.75

/**
 * Where the native traffic lights start so the cluster has the SAME bare space on both sides of the
 * rail. The rail is then 58 + 2 * x wide (the renderer reserves exactly that via
 * `--window-native-start`), so a configured width narrower than the cluster + two margins renders at
 * that width instead of clipping a light.
 */
export function trafficLightX(width: number = navRailWidth): number {
  const centred = (width - MACOS_TRAFFIC_LIGHTS_WIDTH) / 2

  return Math.max(TRAFFIC_LIGHT_MARGIN, centred) - TRAFFIC_LIGHT_INK_INSET
}

/** The raw `desktop.nav_rail_width` value, or undefined when the file does not set it. */
function rawNavRailWidth(yamlText: string): string | undefined {
  const lines = String(yamlText ?? '').split(/\r?\n/)
  const start = lines.findIndex(line => /^desktop:\s*(#.*)?$/.test(line))
  let raw: string | undefined

  for (let i = start + 1; start >= 0 && i < lines.length && !/^[^\s#]/.test(lines[i]); i += 1) {
    const keyed = /^ {2}nav_rail_width:\s*(.*?)\s*$/.exec(lines[i])
    const value = keyed?.[1].replace(/\s+#.*$/, '').trim().replace(/^(['"])(.*)\1$/, '$2')

    if (value) {
      raw = value
    }
  }

  return raw
}

/**
 * Apply `desktop.nav_rail_width` from config.yaml text: a whole number of px inside the rail's
 * range. A value that is not one is ignored with one warning, so a typo keeps the rail the app
 * shipped with instead of squeezing the lights off it.
 */
export function applyNavRailWidthFromConfig(
  yamlText: string,
  log: Pick<Console, 'log' | 'warn'> = console
): number {
  const raw = rawNavRailWidth(yamlText)

  if (raw === undefined) {
    return navRailWidth
  }

  const width = Number(raw)
  const whole = Number.isFinite(width) && Number.isInteger(width)

  if (!whole || width < NAV_RAIL_MIN_WIDTH || width > NAV_RAIL_MAX_WIDTH) {
    log.warn(
      `[hermes] config.yaml: desktop.nav_rail_width was ignored. It takes a whole number of px from ` +
        `${NAV_RAIL_MIN_WIDTH} to ${NAV_RAIL_MAX_WIDTH}; keeping ${navRailWidth}.`
    )

    return navRailWidth
  }

  navRailWidth = width
  log.log(`[hermes] desktop.nav_rail_width from config.yaml: ${width}px`)

  return navRailWidth
}

/** A later read (a live config refresh) replaces the seated width; tests start from the default. */
export function setNavRailWidthPx(width: number): void {
  navRailWidth = Math.min(NAV_RAIL_MAX_WIDTH, Math.max(NAV_RAIL_MIN_WIDTH, Math.round(width)))
}
