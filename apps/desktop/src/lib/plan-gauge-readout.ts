import { formatPercentUsed, formatResetsIn } from '@/lib/usage-percent'

/** The `usage.plan_gauge` the status-bar pill reads (gateway/session_usage.py::plan_gauge). */
export interface PlanGaugeWire {
  /** Host-computed percent, not Google's: the pill prefixes `~`. */
  estimated?: boolean | null
  id: string
  label: string
  /** The pill's tooltip, when the provider supplies its own wording. */
  note?: null | string
  resets_at_ms?: null | number
  /** A bare count that replaces the percent ("3.1M tok · 30d"). */
  text?: null | string
  used_bp: number
}

export interface PlanGaugeReadout {
  /** 0..1 share used; 0 for a count, which has none (so no warning colours). */
  used: number
  /** What follows the window title in the pill: "9%", "~9%" or the count. */
  value: string
  /** Tooltip override; null = the stock "N% of your plan's usage used" sentence. */
  title: null | string
}

export function planGaugeReadout(gauge: PlanGaugeWire, nowMs = Date.now()): PlanGaugeReadout {
  const text = gauge.text?.trim()

  if (text) {
    return { title: gauge.note || null, used: 0, value: text }
  }

  const used = Math.min(1, Math.max(0, gauge.used_bp / 10_000))
  const percent = formatPercentUsed(used)

  if (gauge.estimated) {
    const resets = formatResetsIn(gauge.resets_at_ms, nowMs)
    const note = gauge.note || 'Estimated from this machine’s usage'

    return { title: `~${percent} used (estimate) · ${note}${resets ? ` · resets in ${resets}` : ''}`, used, value: `~${percent}` }
  }

  return { title: null, used, value: percent }
}
