import assert from 'node:assert/strict'

import { beforeEach, describe, test } from 'vitest'

import {
  applyNavRailWidthFromConfig,
  NAV_RAIL_DEFAULT_WIDTH,
  NAV_RAIL_MAX_WIDTH,
  NAV_RAIL_MIN_WIDTH,
  navRailWidthPx,
  setNavRailWidthPx,
  trafficLightX
} from './nav-rail-width'

const quiet = { log: () => undefined, warn: () => undefined }

function warnings() {
  const seen: string[] = []

  return {
    log: () => undefined,
    seen,
    warn: (message: string) => seen.push(message)
  }
}

beforeEach(() => {
  setNavRailWidthPx(NAV_RAIL_DEFAULT_WIDTH)
})

describe('applyNavRailWidthFromConfig', () => {
  test('reads desktop.nav_rail_width under the desktop mapping', () => {
    const yaml = ['desktop:', '  font_family: ""', '  nav_rail_width: 64', 'session:', '  x: 1'].join('\n')

    assert.equal(applyNavRailWidthFromConfig(yaml, quiet), 64)
    assert.equal(navRailWidthPx(), 64)
  })

  test('keeps the shipped width when the file does not set it', () => {
    assert.equal(applyNavRailWidthFromConfig('desktop:\n  font_family: ""\n', quiet), NAV_RAIL_DEFAULT_WIDTH)
    assert.equal(applyNavRailWidthFromConfig('', quiet), NAV_RAIL_DEFAULT_WIDTH)
    assert.equal(applyNavRailWidthFromConfig('session:\n  nav_rail_width: 40\n', quiet), NAV_RAIL_DEFAULT_WIDTH)
  })

  test('does not read a same-named key out of another section', () => {
    const yaml = ['other:', '  nav_rail_width: 70', 'desktop:', '  nav_rail_width: 66'].join('\n')

    assert.equal(applyNavRailWidthFromConfig(yaml, quiet), 66)
  })

  test('ignores a value the rail cannot take, keeping the current width', () => {
    const log = warnings()

    assert.equal(applyNavRailWidthFromConfig('desktop:\n  nav_rail_width: 10\n', log), NAV_RAIL_DEFAULT_WIDTH)
    assert.equal(applyNavRailWidthFromConfig('desktop:\n  nav_rail_width: wide\n', log), NAV_RAIL_DEFAULT_WIDTH)
    assert.equal(applyNavRailWidthFromConfig('desktop:\n  nav_rail_width: 64.5\n', log), NAV_RAIL_DEFAULT_WIDTH)
    assert.equal(log.seen.length, 3)
    assert.match(log.seen[0], new RegExp(`keeping ${NAV_RAIL_DEFAULT_WIDTH}`))
  })

  test('reads through quotes and a trailing comment', () => {
    assert.equal(applyNavRailWidthFromConfig('desktop:\n  nav_rail_width: "72"  # tighter rail\n', quiet), 72)
  })

  test('clamps a programmatic width to the lights-safe range', () => {
    setNavRailWidthPx(20)
    assert.equal(navRailWidthPx(), NAV_RAIL_MIN_WIDTH)

    setNavRailWidthPx(400)
    assert.equal(navRailWidthPx(), NAV_RAIL_MAX_WIDTH)
  })
})

describe('trafficLightX', () => {
  test('centres the 58px cluster in the rail', () => {
    assert.equal(trafficLightX(80), 11)
    assert.equal(trafficLightX(64), 3)
    assert.equal(trafficLightX(62), 2)
  })

  test('never seats a light off the rail’s left edge', () => {
    assert.equal(trafficLightX(40), 2)
  })
})
