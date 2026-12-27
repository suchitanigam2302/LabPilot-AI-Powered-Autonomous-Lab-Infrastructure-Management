import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, test, vi } from 'vitest'
import { App } from '../App'
import type { Schemas } from '../api/client'

const computer = {
  id: 'c1',
  lab_id: 'l1',
  lab_name: 'Physics',
  name: 'PC-01',
  hostname: 'PC-01',
  health: 'critical',
  last_seen_at: '2026-12-26T09:00:00Z',
  latest: { cpu_percent: 12, memory_percent: 40, disk_max_percent: 96 },
  can_request_actions: true,
}
const dashboard = {
  generated_at: '2026-12-26T09:00:00Z',
  monitoring_enabled: true,
  checks_delayed: false,
  computers: 4,
  reporting: 1,
  cpu_percent: 12,
  memory_percent: null,
  disk_max_percent: 96,
  health: [
    { health: 'offline', count: 3 },
    { health: 'critical', count: 1 },
  ],
  labs: [{ id: 'l1', name: 'Physics', computers: 4, health: [], hours_known: true }],
  attention: [computer],
  alerts: { critical: 2, warning: 1, info: 0 },
  outages: [{ lab_id: 'l1', lab_name: 'Physics', offline: 3, computers: 4 }],
  pending_requests: 2,
  pending_for_you: 1,
  running_actions: 0,
} as unknown as Schemas['Dashboard']
const settings: Schemas['AiSettingsState'] = {
  enabled: true,
  daily_limit: 20,
  used_today: 3,
  provider: 'gemini',
  model: 'gemini-3.8-flash',
}
const empty = { items: [], next_cursor: null }

type Answer = { status?: number; body: unknown }
let answers: Record<string, Answer> = {}
let sent: [path: string, body: unknown][] = []

function open(path: string, role = 'org_admin') {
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
        roles: [{ role, lab_id: null }],
      },
    ],
  }
  answers['/me'] = { body: me }
  window.history.replaceState(null, '', `/orgs/o1/${path}`)
  render(<App />)
}

beforeEach(() => {
  sent = []
  answers = { '/dashboard': { body: dashboard }, '/ai-settings': { body: settings } }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, init: RequestInit) => {
      const path = url.replace('/api/v1', '').replace('/orgs/o1', '').split('?')[0] ?? ''
      if (init.method !== 'GET') sent.push([path, init.body ? JSON.parse(init.body as string) : null])
      await Promise.resolve()
      const answer = answers[path] ?? { body: path.endsWith('/metrics') ? { start: 0, end: 1, points: [] } : empty }
      return Response.json(answer.body, { status: answer.status ?? 200 })
    }),
  )
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

test('the dashboard shows what the server counted, and says when a reading is missing', async () => {
  open('dashboard')
  expect(await screen.findByText('2 critical, 1 warning')).toBeDefined()
  expect(screen.getByText('1 for you to decide')).toBeDefined()
  expect(screen.getByText(/3 of 4 computers are offline/)).toBeDefined()
  expect(screen.getAllByText('No data').length).toBeGreaterThan(0)
  expect(screen.getByRole('link', { name: 'PC-01' }).getAttribute('href')).toBe('/orgs/o1/computers/c1')
  expect(screen.getByRole('link', { name: /^Maintenance 1 waiting for you/ })).toBeDefined()
})

test('delayed checks are never shown as good news', async () => {
  answers['/dashboard'] = { body: { ...dashboard, checks_delayed: true, attention: [] } }
  open('dashboard')
  expect(await screen.findByText(/The automatic checks are delayed/)).toBeDefined()
  expect(screen.getByText('No known problems.')).toBeDefined()
  expect(screen.queryByText('No computer has a problem.')).toBeNull()
})

test('a lab without opening hours is pointed out', async () => {
  const labs = [{ id: 'l1', name: 'Physics', computers: 4, health: [], hours_known: false }]
  answers['/dashboard'] = { body: { ...dashboard, labs } }
  open('dashboard')
  expect(await screen.findByText(/Offline alerts are off for Physics/)).toBeDefined()
  expect(screen.getByRole('link', { name: 'Set opening hours' }).getAttribute('href')).toBe('/orgs/o1/labs')
})

test('a lab outage is one alert without a computer', async () => {
  const outage = {
    id: 'a1',
    computer_id: null,
    computer_name: null,
    lab_id: 'l1',
    lab_name: 'Physics',
    rule: { name: 'Computer offline', metric: 'offline', duration_minutes: 10 },
    status: 'open',
    severity: 'critical',
    last_value: 12,
    opened_at: '2026-12-26T09:00:00Z',
    can_acknowledge: true,
  }
  answers['/alerts'] = { body: { items: [outage], next_cursor: null } }
  open('alerts')
  expect(await screen.findByText(/12 computers went silent together/)).toBeDefined()
  expect(screen.getByRole('link', { name: 'Physics' }).getAttribute('href')).toBe('/orgs/o1/labs/l1')
  expect(screen.queryByRole('link', { name: 'Diagnose with AI' })).toBeNull()
})

test('adding a lab asks for its opening hours', async () => {
  open('labs')
  fireEvent.change(await screen.findByLabelText('Name'), { target: { value: 'Chemistry' } })
  const choice = screen.getByLabelText<HTMLSelectElement>('When is the lab open?')
  expect(choice.value).toBe('')
  expect(choice.required).toBe(true)
  const add = async (value: string) => {
    fireEvent.change(screen.getByLabelText('When is the lab open?'), { target: { value } })
    if (value === 'days') fireEvent.change(screen.getByLabelText('Friday closes'), { target: { value: '13:00' } })
    const before = sent.length
    fireEvent.submit(screen.getByRole('button', { name: 'Add lab' }))
    await vi.waitFor(() => expect(sent.length).toBe(before + 1))
    await vi.waitFor(() => expect(screen.getByLabelText<HTMLSelectElement>('When is the lab open?').value).toBe(''))
    return (sent.at(-1)?.[1] as { operating_hours: Record<string, unknown> | null }).operating_hours
  }
  expect(await add('unknown')).toBeNull()
  expect(await add('always')).toEqual({})
  const hours = await add('days')
  expect(hours).toMatchObject({ mon: { opens: '09:00', closes: '17:00' }, fri: { opens: '09:00', closes: '13:00' } })
  expect(Object.keys(hours ?? {})).toHaveLength(5)
})

test('a new organization sees the first steps instead of empty tables', async () => {
  answers['/dashboard'] = { body: { ...dashboard, computers: 0, attention: [], outages: [] } }
  open('dashboard')
  expect(await screen.findByRole('heading', { name: 'Set up monitoring' })).toBeDefined()
  expect(screen.queryByRole('table')).toBeNull()
})

test('a failure is shown with a way to try again', async () => {
  answers['/dashboard'] = { status: 500, body: { detail: 'The database is resting.' } }
  open('dashboard')
  expect(await screen.findByText('The database is resting.')).toBeDefined()
  answers['/dashboard'] = { body: dashboard }
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  expect(await screen.findByText('2 critical, 1 warning')).toBeDefined()
})

test('without an AI provider the assistant says so and offers no form', async () => {
  answers['/ai-settings'] = { body: { ...settings, enabled: false, provider: 'none', model: null } }
  open('assistant')
  expect(await screen.findByText(/no AI provider set up yet/)).toBeDefined()
  expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull()
})

test('only an administrator is offered the AI switch', async () => {
  answers['/ai-settings'] = { body: { ...settings, enabled: false } }
  open('assistant', 'technician')
  expect(await screen.findByText(/An administrator can turn it on/)).toBeDefined()
  expect(screen.queryByRole('link', { name: 'AI settings' })).toBeNull()
})

test('only the text that the person saw is sent to the AI', async () => {
  answers['/computers'] = { body: { items: [computer], next_cursor: null } }
  answers['/diagnoses/description-preview'] = { body: { description: '[removed] screen is black' } }
  answers['/diagnoses'] = { body: { ...empty, id: 'd1' } }
  open('assistant')
  fireEvent.change(await screen.findByLabelText('Description (optional)'), {
    target: { value: 'Ravi screen is black' },
  })
  fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
  expect((await screen.findByTestId('preview')).textContent).toBe('[removed] screen is black')
  expect(sent.map(([path]) => path)).toEqual(['/diagnoses/description-preview'])
  fireEvent.click(screen.getByRole('button', { name: 'Send this and start' }))
  await vi.waitFor(() =>
    expect(sent[1]).toEqual([
      '/diagnoses',
      { computer_id: 'c1', symptom: 'slow', description: '[removed] screen is black' },
    ]),
  )
})

test('a report names its evidence, its limits and its author', async () => {
  const diagnosis = {
    id: 'd1',
    computer_id: 'c1',
    computer_name: 'PC-01',
    lab_name: 'Physics',
    symptom: 'disk_space',
    description: null,
    requested_by_name: 'Sam',
    status: 'completed',
    failure_code: null,
    provider: 'fake',
    model: 'test-rules-1',
    created_at: '2026-12-26T09:00:00Z',
    finished_at: '2026-12-26T09:01:00Z',
    proposals: [],
    steps: [{ seq: 1, evidence_id: 'E1', tool_name: 'get_computer', arguments: {}, result: {}, outcome: 'ok' }],
    report: {
      summary: 'The drive is <b>full</b>.',
      probable_causes: [{ cause: 'Old files', confidence: 'high', evidence_ids: ['E1'] }],
      evidence: [{ id: 'E1', finding: '96% used' }],
      recommendations: ['Delete old files'],
      limitations: ['No temperature'],
    },
  }
  answers['/diagnoses/d1'] = { body: diagnosis }
  open('assistant/d1')
  expect(await screen.findByText('The drive is <b>full</b>.')).toBeDefined()
  expect(screen.getByText(/A test model with fixed rules wrote this, not an AI/)).toBeDefined()
  expect(screen.getByText(/in the model’s own estimate/)).toBeDefined()
  expect(screen.getAllByRole('link', { name: 'E1' })[0]?.getAttribute('href')).toBe('#E1')
  expect(screen.getByText('No temperature')).toBeDefined()
})
