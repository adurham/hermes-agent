// Evidence for a composer that shows up twice. Each chat surface owns ONE host element
// (floating-surface.tsx) that is appended imperatively to its pane or, while floating, to <body>.
// Two live hosts for one owner, or two visible floating hosts, mean a teardown skipped its cleanup or
// two surfaces mounted for one session. Reported to desktop.log from the layout effect that places a
// host, at most once a minute per owner; it never changes what is mounted.
const reportedAt = new Map<string, number>()
const QUIET_MS = 60_000

function describeHost(host: HTMLElement): string {
  const parent = host.parentElement

  return [
    `owner=${host.dataset.composerOwner ?? '?'}`,
    host.isConnected ? 'connected' : 'detached',
    `parent=${parent?.tagName.toLowerCase() ?? 'none'}${parent?.dataset.slot ? `[${parent.dataset.slot}]` : ''}`,
    host.hasAttribute('data-pane-hidden') ? 'pane-hidden' : 'pane-visible',
    `display=${host.style.display || 'default'}`,
    `group=${host.dataset.treeGroup ?? '?'}`
  ].join(' ')
}

export function auditComposerHosts(owner: string, floating: boolean, now: number = Date.now()): void {
  const hosts = [...document.querySelectorAll<HTMLElement>('[data-composer-owner]')]
  const sameOwner = hosts.filter(host => host.dataset.composerOwner === owner)

  // A float shows exactly one composer for the whole window; docked splits each show their own.
  const visibleFloating = floating
    ? hosts.filter(host => host.style.display !== 'none' && !host.hasAttribute('data-pane-hidden'))
    : []

  if (sameOwner.length < 2 && visibleFloating.length < 2) {
    return
  }

  const last = reportedAt.get(owner)

  if (last !== undefined && now - last < QUIET_MS) {
    return
  }

  reportedAt.set(owner, now)

  try {
    window.hermesDesktop?.logLine?.(
      `[composer] duplicate host: owner=${owner} sameOwner=${sameOwner.length} visibleFloating=${visibleFloating.length} :: ${hosts.map(describeHost).join(' | ')}`
    )
  } catch {
    // Diagnostics only.
  }
}
