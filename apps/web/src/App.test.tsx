import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { App } from './App'

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

test.each([
  ['ready', () => Response.json({ status: 'ready' }), /database are running/],
  ['database down', () => Response.json({ status: 'not_ready' }, { status: 503 }), /database is unavailable/],
  ['proxy error', () => new Response('Bad gateway', { status: 502 }), /cannot be reached/],
])('shows the server status: %s', async (_name, respond, expected) => {
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(respond())))
  render(<App />)
  expect(await screen.findByText(expected)).toBeDefined()
})
