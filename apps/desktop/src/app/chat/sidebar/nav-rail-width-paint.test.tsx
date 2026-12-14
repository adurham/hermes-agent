// Fork: `desktop.nav_rail_width` must reach the painted column, not just the store. The nav's own
// layout effect publishes the effective width as `--portal-rail-width`, and every CSS rule and
// popover offset measures from that variable — so this is the seam that decides whether the rail
// actually gets narrower (electron/nav-rail-width.ts moves the macOS lights to match it).
import { act, cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { RootTooltipProvider } from '@/components/ui/tooltip'
import { $globalNavCollapsed } from '@/store/global-nav'
import { setNavRailWidthFromConfig } from '@/store/nav-rail-width'

import { SimplifiedGlobalNav } from './simplified-global-nav'

/** The nav publishes the painted column on the root element; read it without the bare global. */
function root(): HTMLElement {
  return window.document.documentElement
}

function paintedRailWidth(): string {
  return root().style.getPropertyValue('--portal-rail-width').trim()
}

function mount() {
  render(
    <MemoryRouter initialEntries={['/']}>
      <RootTooltipProvider>
        <SimplifiedGlobalNav onNavigate={vi.fn()} />
      </RootTooltipProvider>
    </MemoryRouter>
  )
}

afterEach(() => {
  cleanup()
  root().style.removeProperty('--portal-rail-width')
  root().removeAttribute('data-global-nav-collapsed')
  $globalNavCollapsed.set(false)
  setNavRailWidthFromConfig(undefined)
})

describe('the configured rail width on the painted column', () => {
  it('paints the collapsed rail at the configured width', () => {
    setNavRailWidthFromConfig(64)
    $globalNavCollapsed.set(true)

    mount()

    expect(paintedRailWidth()).toBe('64px')
  })

  it('follows a config change made while the rail is collapsed', () => {
    setNavRailWidthFromConfig(64)
    $globalNavCollapsed.set(true)
    mount()

    expect(paintedRailWidth()).toBe('64px')

    act(() => setNavRailWidthFromConfig(80))

    expect(paintedRailWidth()).toBe('80px')
  })

  it('announces the lights-safe minimum rather than a value that would clip them', () => {
    setNavRailWidthFromConfig(10)
    $globalNavCollapsed.set(true)

    mount()

    expect(paintedRailWidth()).toBe('62px')
    expect(screen.getByRole('separator', { hidden: true }).getAttribute('aria-valuemin')).toBe('62')
  })
})
