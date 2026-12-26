import { useCallback, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { formatTime } from '../lib/format'

export type Point = { at: number; value: number | null }

const height = 150
const plot = { left: 40, right: 12, top: 12, bottom: 22 }
const innerHeight = height - plot.top - plot.bottom

/** Split where readings are missing, so a gap is never drawn as a line. */
export function segments(points: Point[], step: number): { at: number; value: number }[][] {
  const result: { at: number; value: number }[][] = []
  let previous: number | null = null
  for (const { at, value } of points) {
    if (value === null) continue
    if (previous === null || at - previous > step * 1.5) result.push([])
    result.at(-1)?.push({ at, value })
    previous = at
  }
  return result
}

/** One measure over time, from 0 to 100%. */
export function PercentChart({
  title,
  points,
  start,
  end,
  step,
}: {
  title: string
  points: Point[]
  start: number
  end: number
  step: number
}) {
  const [active, setActive] = useState<number>()
  // Drawn at its real size, so the text stays readable on a phone.
  const [width, setWidth] = useState(720)
  const measure = useCallback((figure: HTMLElement | null) => {
    if (!figure) return
    const observer = new ResizeObserver(() => setWidth(Math.max(240, figure.clientWidth)))
    observer.observe(figure)
    return () => observer.disconnect()
  }, [])
  const innerWidth = width - plot.left - plot.right
  const known = points.filter((p): p is { at: number; value: number } => p.value !== null)
  const x = (at: number) => plot.left + (Math.max(0, at - start) / (end - start)) * innerWidth
  const y = (value: number) => plot.top + (1 - value / 100) * innerHeight
  const shown = active === undefined ? undefined : known[Math.min(active, known.length - 1)]
  const last = known.at(-1)
  const days = end - start > 2 * 86_400_000
  const tick = new Intl.DateTimeFormat(
    undefined,
    days ? { day: 'numeric', month: 'short' } : { hour: '2-digit', minute: '2-digit' },
  )

  function follow(event: PointerEvent<SVGSVGElement>) {
    const box = event.currentTarget.getBoundingClientRect()
    const at = start + (((event.clientX - box.left) / box.width) * width - plot.left) * ((end - start) / innerWidth)
    let nearest = 0
    known.forEach((p, i) => {
      if (Math.abs(p.at - at) < Math.abs((known[nearest]?.at ?? 0) - at)) nearest = i
    })
    setActive(nearest)
  }
  function move(event: KeyboardEvent) {
    const change = { ArrowLeft: -1, ArrowRight: 1 }[event.key]
    if (!change) return
    event.preventDefault()
    setActive(Math.min(known.length - 1, Math.max(0, (active ?? known.length) + change)))
  }

  return (
    <figure ref={measure} className="mt-6">
      <figcaption className="flex justify-between text-sm">
        <span className="font-medium">{title}</span>
        <span aria-live="polite" className="text-slate-700">
          {shown && (
            <>
              <strong>{shown.value.toFixed(0)}%</strong> {formatTime(new Date(shown.at).toISOString())}
            </>
          )}
        </span>
      </figcaption>
      {known.length === 0 ? (
        <p className="py-6 text-sm text-slate-600">No readings in this period.</p>
      ) : (
        <svg
          viewBox={`0 0 ${width} ${height}`}
          className="w-full touch-pan-y"
          role="img"
          tabIndex={0}
          aria-label={`${title}, latest ${last?.value.toFixed(0)}%. Use the arrow keys to read values.`}
          onPointerMove={follow}
          onPointerLeave={() => setActive(undefined)}
          onBlur={() => setActive(undefined)}
          onKeyDown={move}
        >
          {[0, 50, 100].map((value) => (
            <g key={value}>
              <line x1={plot.left} x2={width - plot.right} y1={y(value)} y2={y(value)} stroke="#e2e8f0" />
              <text x={plot.left - 6} y={y(value) + 4} textAnchor="end" fontSize="11" fill="#475569">
                {value}%
              </text>
            </g>
          ))}
          {(width < 480 ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]).map((share) => (
            <text
              key={share}
              x={plot.left + share * innerWidth}
              y={height - 5}
              textAnchor={share === 0 ? 'start' : share === 1 ? 'end' : 'middle'}
              fontSize="11"
              fill="#475569"
            >
              {tick.format(start + share * (end - start))}
            </text>
          ))}
          {segments(points, step).map((part) => (
            <polyline
              key={part[0]?.at}
              points={part.map((p) => `${x(p.at)},${y(p.value)}`).join(' ')}
              fill="none"
              stroke="#257de0"
              strokeWidth="2"
              strokeLinejoin="round"
              strokeLinecap="round"
            />
          ))}
          {shown && (
            <line x1={x(shown.at)} x2={x(shown.at)} y1={plot.top} y2={plot.top + innerHeight} stroke="#94a3b8" />
          )}
          {[shown ?? last].map(
            (dot) =>
              dot && (
                <circle key="dot" cx={x(dot.at)} cy={y(dot.value)} r="4" fill="#257de0" stroke="#fff" strokeWidth="2" />
              ),
          )}
        </svg>
      )}
    </figure>
  )
}
