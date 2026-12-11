import { describe, expect, it } from 'vitest'

import { planGaugeReadout } from './plan-gauge-readout'

describe('planGaugeReadout', () => {
  it('keeps a provider-reported window exactly as before: bare percent, stock tooltip', () => {
    expect(planGaugeReadout({ id: 'week', label: 'Current week', used_bp: 900 })).toEqual({
      title: null,
      used: 0.09,
      value: '9%'
    })
  })

  it('prints a bare count in place of a percent, with no warning share', () => {
    const readout = planGaugeReadout({
      id: 'window',
      label: 'Gemini',
      note: 'Estimate from this machine',
      text: '3.1M tok · 30d',
      used_bp: 0
    })

    expect(readout).toEqual({ title: 'Estimate from this machine', used: 0, value: '3.1M tok · 30d' })
  })

  it('marks a host-computed percent with a tilde and says so in the tooltip', () => {
    const readout = planGaugeReadout({ estimated: true, id: 'month', label: 'Monthly', note: 'this machine only', used_bp: 910 })

    expect(readout.value).toBe('~9%')
    expect(readout.title).toContain('estimate')
    expect(readout.title).toContain('this machine only')
    expect(readout.used).toBeCloseTo(0.091)
  })

  it('ignores a blank text and falls back to the percent', () => {
    expect(planGaugeReadout({ id: 'day', label: 'Today', text: '  ', used_bp: 4200 }).value).toBe('42%')
  })
})
