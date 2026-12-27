import type { Schemas } from '../api/client'

export type Health = Schemas['Computer']['health']

/** A symbol and a word, so the state never depends on color alone. */
export const healthLabels: Record<Health, { name: string; symbol: string; style: string }> = {
  critical: { name: 'Critical', symbol: '✕', style: 'bg-red-100 text-red-900' },
  warning: { name: 'Warning', symbol: '!', style: 'bg-amber-100 text-amber-950' },
  offline: { name: 'Offline', symbol: '○', style: 'bg-slate-200 text-slate-900' },
  switched_off: { name: 'Switched off', symbol: '⏻', style: 'bg-slate-100 text-slate-800' },
  waiting: { name: 'Waiting for data', symbol: '…', style: 'bg-slate-100 text-slate-800' },
  unchecked: { name: 'Checks delayed', symbol: '?', style: 'bg-amber-50 text-amber-950' },
  healthy: { name: 'Healthy', symbol: '✓', style: 'bg-emerald-100 text-emerald-950' },
  monitoring_off: { name: 'Monitoring off', symbol: '–', style: 'bg-slate-100 text-slate-800' },
}

export function HealthBadge({ health }: { health: Health }) {
  const { name, symbol, style } = healthLabels[health]
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded px-2 py-0.5 text-sm font-medium whitespace-nowrap ${style}`}
    >
      <span aria-hidden="true">{symbol}</span>
      {name}
    </span>
  )
}
