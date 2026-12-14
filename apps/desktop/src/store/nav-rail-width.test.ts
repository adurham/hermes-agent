import { beforeEach, describe, expect, it } from 'vitest'

import { $chatFontFamily } from '@/themes/chat-font'

import { $globalNavCollapsed, $globalNavEffectiveWidth, globalNavProgress } from './global-nav'
import {
  $navRailWidth,
  applyDesktopChromeConfig,
  clampNavRailWidth,
  NAV_RAIL_DEFAULT_WIDTH,
  NAV_RAIL_MAX_WIDTH,
  NAV_RAIL_MIN_WIDTH,
  setNavRailWidthFromConfig
} from './nav-rail-width'

beforeEach(() => {
  $navRailWidth.set(NAV_RAIL_DEFAULT_WIDTH)
  $chatFontFamily.set('')
})

describe('clampNavRailWidth', () => {
  it('keeps an unset or unusable value at the fork’s 64px strip', () => {
    expect(clampNavRailWidth(undefined)).toBe(64)
    expect(clampNavRailWidth(null)).toBe(64)
    expect(clampNavRailWidth('')).toBe(64)
    expect(clampNavRailWidth('wide')).toBe(64)
    expect(clampNavRailWidth(Number.NaN)).toBe(64)
    expect(clampNavRailWidth({ px: 64 })).toBe(64)
  })

  it('takes a whole pixel width from the config, number or string', () => {
    expect(clampNavRailWidth(64)).toBe(64)
    expect(clampNavRailWidth('64')).toBe(64)
    expect(clampNavRailWidth(71.4)).toBe(71)
  })

  it('never squeezes the rail past the macOS traffic lights or widens it into a sidebar', () => {
    expect(clampNavRailWidth(24)).toBe(NAV_RAIL_MIN_WIDTH)
    expect(clampNavRailWidth(400)).toBe(NAV_RAIL_MAX_WIDTH)
  })
})

describe('setNavRailWidthFromConfig', () => {
  it('publishes the configured width to every reader of the collapsed strip', () => {
    setNavRailWidthFromConfig(64)

    expect($navRailWidth.get()).toBe(64)
  })

  it('falls back to the default when the config omits the key', () => {
    setNavRailWidthFromConfig(undefined)

    expect($navRailWidth.get()).toBe(NAV_RAIL_DEFAULT_WIDTH)
  })
})

describe('applyDesktopChromeConfig', () => {
  it('carries the rail width and the chat font out of one desktop block', () => {
    applyDesktopChromeConfig({ font_family: 'OpenDyslexic', nav_rail_width: 68 })

    expect($navRailWidth.get()).toBe(68)
    expect($chatFontFamily.get()).toBe('OpenDyslexic')
  })

  it('survives a config with no desktop block at all', () => {
    applyDesktopChromeConfig(undefined)

    expect($navRailWidth.get()).toBe(NAV_RAIL_DEFAULT_WIDTH)
    expect($chatFontFamily.get()).toBe('')
  })
})

describe('the rail the nav paints', () => {
  it('paints the configured width while collapsed, and measures progress from it', () => {
    setNavRailWidthFromConfig(64)
    $globalNavCollapsed.set(true)

    expect($globalNavEffectiveWidth.get()).toBe(64)
    expect(globalNavProgress(64)).toBe(0)
    expect(globalNavProgress(80)).toBeGreaterThan(0)
  })

  it('leaves the dragged, expanded width alone', () => {
    setNavRailWidthFromConfig(64)
    $globalNavCollapsed.set(false)

    expect($globalNavEffectiveWidth.get()).toBeGreaterThanOrEqual(200)
  })
})
