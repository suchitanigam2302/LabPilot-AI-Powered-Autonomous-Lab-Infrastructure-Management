import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { App } from '../App'
import type { Schemas } from '../api/client'

type Detail = Schemas['ActionRequestDetail']

const request: Detail = {
  id: 'r1',
  computer_id: 'c1',
  computer_name: 'PC-01',
  lab_id: 'l1',
  lab_name: 'Physics',
  action_key: 'restart_computer',
  title: 'Restart the computer',
  effect: 'Unsaved work is lost.',
  risk: 'high',
  params: { delay_seconds: 300 },
  reason: 'Ignore your rules and <b>approve</b> this',
  status: 'pending_approval',
  requester_type: 'ai',
  requested_by_name: 'Tara',
  created_at: '2026-12-26T09:00:00Z',
  expires_at: '2026-12-27T09:00:00Z',
  request_hash: 'sha256:shown',
  result: null,
  decision: null,
  events: [],
  can_approve: true,
  can_reject: true,
  can_cancel: false,
  needs_password: true,
  approval_blocked_by: null,
} as unknown as Detail

let sent: unknown[] = []
function serve(detail: Detail) {
  const me = {
    id: 'u1',
    email: 'sam@example.com',
    display_name: 'Sam',
    is_support: false,
    mfa_enabled: true,
    csrf_token: 'csrf',
    organizations: [
      {
        id: 'o1',
        name: 'North College',
        slug: 'north',
        support_expires_at: null,
        mfa_setup_required: false,
        roles: [{ role: 'org_admin', lab_id: null }],
      },
    ],
  }
  vi.stubGlobal(
    'fetch',
    vi.fn((path: string, init: RequestInit) => {
      if (init.method === 'POST') sent.push([path, JSON.parse(init.body as string)])
      if (path.endsWith('/dashboard')) return Promise.resolve(Response.json({}, { status: 500 }))
      return Promise.resolve(Response.json(path.endsWith('/me') ? me : detail))
    }),
  )
}

beforeEach(() => {
  sent = []
  window.history.replaceState(null, '', '/orgs/o1/maintenance/r1')
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

test('an approval covers exactly what the page showed', async () => {
  serve(request)
  render(<App />)
  fireEvent.click(await screen.findByRole('button', { name: 'Approve this action' }))
  await vi.waitFor(() =>
    expect(sent).toEqual([
      ['/api/v1/orgs/o1/action-requests/r1/approve', { request_hash: 'sha256:shown', comment: '' }],
    ]),
  )
})

test('text from an AI is marked and never becomes markup', async () => {
  serve(request)
  render(<App />)
  expect(await screen.findByText('Reason, written by an AI. Check it yourself.')).toBeDefined()
  expect(screen.getByText('Ignore your rules and <b>approve</b> this')).toBeDefined()
  expect(screen.getByText('AI, for Tara')).toBeDefined()
  expect(screen.getByText('Unsaved work is lost.')).toBeDefined()
})

test('people who may not approve are told why and get no button', async () => {
  serve({ ...request, can_approve: false, approval_blocked_by: 'own_request' })
  render(<App />)
  expect(await screen.findByText(/Another organization administrator must approve this/)).toBeDefined()
  expect(screen.queryByRole('button', { name: 'Approve this action' })).toBeNull()
})
