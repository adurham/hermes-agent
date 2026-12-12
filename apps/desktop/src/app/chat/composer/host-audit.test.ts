// @vitest-environment jsdom

import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { auditComposerHosts } from './host-audit'

const logLine = vi.fn()

function addHost(owner: string, attributes: Record<string, string> = {}) {
  const host = document.createElement('div')
  host.dataset.composerOwner = owner

  for (const [name, value] of Object.entries(attributes)) {
    host.setAttribute(name, value)
  }

  document.body.appendChild(host)

  return host
}

beforeEach(() => {
  Object.assign(window, { hermesDesktop: { logLine } })
})

afterEach(() => {
  document.body.replaceChildren()
  logLine.mockClear()
  Reflect.deleteProperty(window, 'hermesDesktop')
})

it('stays quiet for one host per owner', () => {
  addHost('solo-a')
  addHost('solo-b')

  auditComposerHosts('solo-a', false)

  expect(logLine).not.toHaveBeenCalled()
})

it('reports two live hosts for one owner, once a minute', () => {
  addHost('dup-a')
  addHost('dup-a')

  auditComposerHosts('dup-a', false, 1_000)
  auditComposerHosts('dup-a', false, 2_000)

  expect(logLine).toHaveBeenCalledTimes(1)
  expect(logLine.mock.calls[0]![0]).toContain('sameOwner=2')
  expect(logLine.mock.calls[0]![0]).toContain('owner=dup-a')

  auditComposerHosts('dup-a', false, 62_000)

  expect(logLine).toHaveBeenCalledTimes(2)
})

it('reports two visible floating composers but not a hidden tab with one', () => {
  addHost('float-a')
  addHost('float-b', { 'data-pane-hidden': '' })

  auditComposerHosts('float-a', true)

  expect(logLine).not.toHaveBeenCalled()

  addHost('float-c')

  auditComposerHosts('float-a', true)

  expect(logLine).toHaveBeenCalledTimes(1)
  expect(logLine.mock.calls[0]![0]).toContain('visibleFloating=2')
})
