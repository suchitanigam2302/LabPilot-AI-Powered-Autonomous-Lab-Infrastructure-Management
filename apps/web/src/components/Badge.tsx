import type { ReactNode } from 'react'
import type { Schemas } from '../api/client'

const tones = {
  critical: 'bg-red-100 text-red-900',
  warning: 'bg-amber-100 text-amber-950',
  info: 'bg-sky-100 text-sky-950',
  good: 'bg-emerald-100 text-emerald-950',
  neutral: 'bg-slate-200 text-slate-900',
}
export type Tone = keyof typeof tones

/** A symbol and words, so the meaning never depends on color alone. */
export function Badge({ tone, symbol, children }: { tone: Tone; symbol?: string; children: ReactNode }) {
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded px-2 py-0.5 text-sm font-medium whitespace-nowrap ${tones[tone]}`}
    >
      {symbol && <span aria-hidden="true">{symbol}</span>}
      {children}
    </span>
  )
}

const severities = {
  critical: ['critical', '✕', 'Critical'],
  warning: ['warning', '!', 'Warning'],
  info: ['info', 'i', 'Information'],
} as const

export function SeverityBadge({ severity }: { severity: Schemas['Alert']['severity'] }) {
  const [tone, symbol, name] = severities[severity]
  return (
    <Badge tone={tone} symbol={symbol}>
      {name}
    </Badge>
  )
}
