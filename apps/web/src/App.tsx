import { useEffect, useState } from 'react'

type Status = 'checking' | 'ready' | 'database_down' | 'unreachable'

const POLL_MS = 15_000

const messages: Record<Status, { text: string; dot: string }> = {
  checking: { text: 'Checking the server…', dot: 'bg-slate-400' },
  ready: { text: 'The API and database are running', dot: 'bg-emerald-600' },
  database_down: { text: 'The API is running, but the database is unavailable', dot: 'bg-amber-500' },
  unreachable: { text: 'The API cannot be reached', dot: 'bg-red-600' },
}

async function fetchStatus(signal: AbortSignal): Promise<Status> {
  try {
    const response = await fetch('/readyz', { signal })
    const body = (await response.json()) as { status?: string }
    if (body.status === 'ready') return 'ready'
    if (body.status === 'not_ready') return 'database_down'
  } catch {
    // The proxy answers with a non-JSON error when the API is down.
  }
  return 'unreachable'
}

export function App() {
  const [status, setStatus] = useState<Status>('checking')

  useEffect(() => {
    const controller = new AbortController()
    const check = async () => {
      const next = await fetchStatus(controller.signal)
      if (!controller.signal.aborted) setStatus(next)
    }
    void check()
    const timer = setInterval(() => void check(), POLL_MS)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [])

  const { text, dot } = messages[status]
  return (
    <main className="mx-auto max-w-xl px-6 py-16 text-slate-900">
      <h1 className="text-2xl font-semibold">AI Lab Autopilot</h1>
      <h2 className="mt-8 text-sm font-medium text-slate-600">System status</h2>
      <p role="status" className="mt-2 flex items-center gap-3">
        <span aria-hidden="true" className={`size-2.5 rounded-full ${dot}`} />
        {text}
      </p>
    </main>
  )
}
