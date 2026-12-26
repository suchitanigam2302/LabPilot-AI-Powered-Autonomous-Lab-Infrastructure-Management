import { useCallback, useState } from 'react'
import { api, type Schemas } from '../api/client'
import { formatPercent, formatTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { usePolling } from '../lib/usePolling'
import { PercentChart } from './PercentChart'
import { Loaded, Section, Select, Table } from './ui'

const periods = [
  ['24h', 'Last 24 hours'],
  ['7d', 'Last 7 days'],
  ['30d', 'Last 30 days'],
  ['90d', 'Last 90 days'],
] as const
export const measures = [
  ['cpu', 'Processor'],
  ['memory', 'Memory'],
  ['disk', 'Fullest drive'],
] as const

/** A percentage as text, with a bar that shows how full it is. */
export function Meter({ value }: { value: number | null | undefined }) {
  if (value == null) return <span className="text-slate-600">No data</span>
  return (
    <span className="flex items-center gap-2 tabular-nums">
      <span className="w-9 shrink-0 text-right">{formatPercent(value)}</span>
      <span aria-hidden="true" className="h-1.5 w-16 rounded-full bg-slate-200">
        <span className="block h-full rounded-full bg-[#257de0]" style={{ width: `${Math.min(100, value)}%` }} />
      </span>
    </span>
  )
}

/** One headline number. */
export function Tile({ label, value, note }: { label: string; value: string | number; note?: string }) {
  return (
    <div>
      <p className="text-sm text-slate-600">{label}</p>
      <p className="mt-1 text-3xl font-semibold tabular-nums">{value}</p>
      {note && <p className="mt-1 text-sm text-slate-600">{note}</p>}
    </div>
  )
}

/** Processor, memory and drive use over time, each on its own chart. */
export function UsageHistory({ title = 'History', path }: { title?: string; path: string }) {
  const [period, setPeriod] = useState<string>('24h')
  const load = useCallback(
    () => api<Schemas['MetricSeries']>('GET', `${path}${path.includes('?') ? '&' : '?'}period=${period}`),
    [path, period],
  )
  const series = useLoad(load)
  usePolling(series.reload, 60)
  return (
    <Section title={title}>
      <div className="max-w-xs">
        <Select label="Period" value={period} onChange={(event) => setPeriod(event.target.value)}>
          {periods.map(([value, name]) => (
            <option key={value} value={value}>
              {name}
            </option>
          ))}
        </Select>
      </div>
      <Loaded {...series}>
        {(data) => {
          const points = data.points.map((p) => ({ ...p, time: Date.parse(p.at) }))
          return (
            <>
              {measures.map(([key, name]) => (
                <PercentChart
                  key={key}
                  title={name}
                  start={Date.parse(data.start)}
                  end={Date.parse(data.end)}
                  step={data.step_seconds * 1000}
                  points={points.map((p) => ({ at: p.time, value: p[key] }))}
                />
              ))}
              {data.points.length > 0 && (
                <details className="mt-4 text-sm">
                  <summary className="cursor-pointer font-medium">Show as a table</summary>
                  <div className="mt-3 max-h-96 overflow-y-auto">
                    <Table head={['Time', ...measures.map(([, name]) => name)]}>
                      {data.points.toReversed().map((p) => (
                        <tr key={p.at}>
                          <td>{formatTime(p.at)}</td>
                          {measures.map(([key]) => (
                            <td key={key}>{formatPercent(p[key])}</td>
                          ))}
                        </tr>
                      ))}
                    </Table>
                  </div>
                </details>
              )}
            </>
          )
        }}
      </Loaded>
    </Section>
  )
}
