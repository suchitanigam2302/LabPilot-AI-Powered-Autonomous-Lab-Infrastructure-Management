import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { App } from './App'
import type { Me } from './api/client'

const me: Me = {
  id: 'u1',
  email: 'sam@example.com',
  display_name: 'Sam',
  is_support: false,
  mfa_enabled: false,
  csrf_token: 'csrf',
  organizations: [],
}

type Call = { method: string; path: string; headers: Record<string, string> }
let calls: Call[] = []

function serve(routes: Record<string, () => Response>) {
  vi.stubGlobal(
    'fetch',
    vi.fn((path: string, init: RequestInit) => {
      const method = init.method ?? 'GET'
      calls.push({ method, path, headers: init.headers as Record<string, string> })
      const respond = routes[`${method} ${path.replace('/api/v1', '')}`]
      return Promise.resolve(respond ? respond() : Response.json({}, { status: 404 }))
    }),
  )
}
const problem = (status: number, code: string, detail: string) => () =>
  Response.json({ code, detail }, { status })

beforeEach(() => {
  calls = []
  window.history.replaceState(null, '', '/')
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

test('signed-out visitors see the sign-in page', async () => {
  serve({ 'GET /me': problem(401, 'not_authenticated', '') })
  render(<App />)
  expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeDefined()
})

test('sign-in shows server errors and asks for a code when needed', async () => {
  let response = problem(401, 'invalid_credentials', 'The email or password is not correct.')
  serve({
    'GET /me': problem(401, 'not_authenticated', ''),
    'POST /auth/login': () => response(),
  })
  render(<App />)
  fireEvent.change(await screen.findByLabelText('Email'), { target: { value: 'sam@example.com' } })
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'x' } })
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
  expect((await screen.findByRole('alert')).textContent).toMatch(/not correct/)
  response = () => Response.json({ status: 'mfa_required' })
  fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))
  expect(await screen.findByLabelText('Code')).toBeDefined()
})

test('people without two-step verification are told to set it up first', async () => {
  serve({ 'GET /me': () => Response.json(me) })
  render(<App />)
  expect(await screen.findByText(/Administrators need two-step verification/)).toBeDefined()
  expect(screen.queryByRole('button', { name: 'Create organization' })).toBeNull()
})

test('only administrators see administration pages', async () => {
  const organization = {
    id: 'o1',
    name: 'North College',
    slug: 'north',
    support_expires_at: null,
    mfa_setup_required: false,
  }
  const labs = () => Response.json({ items: [], next_cursor: null })
  window.history.replaceState(null, '', '/orgs/o1/labs')
  serve({
    'GET /me': () =>
      Response.json({ ...me, organizations: [{ ...organization, roles: [{ role: 'technician', lab_id: null }] }] }),
    'GET /orgs/o1/labs?limit=200': labs,
  })
  render(<App />)
  expect(await screen.findByText('No labs yet.')).toBeDefined()
  expect(screen.queryByRole('link', { name: 'Audit log' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Add lab' })).toBeNull()
})

test('writes carry the CSRF token', async () => {
  serve({ 'GET /me': () => Response.json(me), 'POST /auth/logout': () => new Response(null, { status: 204 }) })
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: 'Sign out' }))
  await vi.waitFor(() => expect(calls.some((c) => c.path.endsWith('/auth/logout'))).toBe(true))
  expect(calls.find((c) => c.path.endsWith('/auth/logout'))?.headers['X-CSRF-Token']).toBe('csrf')
})
