import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, test, vi } from 'vitest'
import { App } from '../App'
import type { Schemas } from '../api/client'

const settings: Schemas['AlertEmailSettings'] = {
  can_receive: false,
  critical: true,
  summary: true,
  lab_ids: null,
  quiet_from: null,
  quiet_to: null,
  timezone: 'Asia/Kolkata',
}
let sent: unknown[] = []

function open() {
  const me = {
    id: 'u1',
    email: 'tom@example.com',
    display_name: 'Tom',
    is_support: false,
    mfa_enabled: false,
    email_verified: false,
    email_available: true,
    csrf_token: 'c',
    organizations: [
      {
        id: 'o1',
        name: 'North College',
        slug: 'north',
        support_expires_at: null,
        mfa_setup_required: false,
        roles: [{ role: 'technician', lab_id: null }],
      },
    ],
  }
  const lab = { location: '', timezone: 'UTC', operating_hours: null, can_update: false }
  const labs = [
    { id: 'l1', name: 'Physics', ...lab },
    { id: 'l2', name: 'Chemistry', ...lab },
  ]
  sent = []
  vi.stubGlobal(
    'fetch',
    vi.fn((path: string, init: RequestInit) => {
      if (init.method === 'PUT') {
        sent.push(JSON.parse(init.body as string))
        return Promise.resolve(Response.json({ ...settings, ...(sent.at(-1) as object) }))
      }
      if (path.endsWith('/me')) return Promise.resolve(Response.json(me))
      if (path.endsWith('/alert-email')) return Promise.resolve(Response.json(settings))
      if (path.includes('/labs')) return Promise.resolve(Response.json({ items: labs, next_cursor: null }))
      return Promise.resolve(Response.json({}, { status: 404 }))
    }),
  )
  window.history.replaceState(null, '', '/orgs/o1/alerts/email')
  render(<App />)
}
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

test('people choose labs and quiet hours, and what they saved stays visible', async () => {
  open()
  expect(await screen.findByText(/until you confirm your address/)).toBeDefined()
  fireEvent.click(screen.getByLabelText(/A summary in the morning/))
  fireEvent.click(screen.getByLabelText(/All my labs/))
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect((await screen.findByRole('alert')).textContent).toMatch(/at least one lab/)
  expect(sent).toEqual([])

  fireEvent.click(screen.getByLabelText('Chemistry'))
  fireEvent.click(screen.getByLabelText(/Send nothing/))
  fireEvent.change(screen.getByLabelText('From'), { target: { value: '18:30' } })
  fireEvent.click(screen.getByRole('button', { name: 'Save' }))
  expect(await screen.findByText('Saved.')).toBeDefined()
  expect(sent).toEqual([
    {
      critical: true,
      summary: false,
      lab_ids: ['l2'],
      quiet_from: '18:30',
      quiet_to: '07:00',
      timezone: 'Asia/Kolkata',
    },
  ])
  await waitFor(() => {
    expect(screen.getByLabelText<HTMLInputElement>('Chemistry').checked).toBe(true)
    expect(screen.getByLabelText<HTMLInputElement>('Physics').checked).toBe(false)
    expect(screen.getByLabelText<HTMLInputElement>(/A summary/).checked).toBe(false)
    expect(screen.getByLabelText<HTMLInputElement>('From').value).toBe('18:30')
  })
})
