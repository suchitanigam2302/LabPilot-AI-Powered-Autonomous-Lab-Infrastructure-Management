import { useCallback, useState } from 'react'
import { api, type Page, type Schemas } from '../api/client'
import { ActionButton, Field, Form, Loaded, Notice, Section, Table } from '../components/ui'
import { formatTime, roleNames } from '../lib/format'
import { useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { MonitoringSwitch, ProcessMonitoring } from './Monitoring'
import { useOrganization } from './Organization'

type AuditEvent = Schemas['AuditEvent']

function describeActor(event: AuditEvent): string {
  if (event.actor_type === 'ai') return `AI client of ${event.actor_name ?? 'a former member'}`
  if (event.actor_type === 'agent') return 'Computer'
  const role =
    event.actor_type === 'support'
      ? 'Support staff'
      : roleNames[event.actor_role as keyof typeof roleNames]
  return [event.actor_name ?? 'System', role].filter(Boolean).join(', ')
}

export function AuditLog() {
  const { path } = useOrganization()
  const [older, setOlder] = useState<Page<AuditEvent>[]>([])
  const load = useCallback(() => api<Page<AuditEvent>>('GET', `${path}/audit-events`), [path])
  const first = useLoad(load)
  return (
    <Loaded {...first}>
      {(page) => {
        const pages = [page, ...older]
        const next = pages.at(-1)?.next_cursor
        return (
          <>
            <Table head={['Time', 'Who', 'Event', 'Details']}>
              {pages
                .flatMap((p) => p.items)
                .map((event) => (
                  <tr key={event.seq}>
                    <td className="whitespace-nowrap">{formatTime(event.occurred_at)}</td>
                    <td>{describeActor(event)}</td>
                    <td className="font-mono">{event.event_type}</td>
                    <td className="max-w-md font-mono text-xs break-words">{JSON.stringify(event.data)}</td>
                  </tr>
                ))}
            </Table>
            {next && (
              <div className="mt-4">
                <ActionButton
                  action={async () => {
                    const more = await api<Page<AuditEvent>>('GET', `${path}/audit-events?cursor=${next}`)
                    setOlder([...older, more])
                  }}
                >
                  Show older events
                </ActionButton>
              </div>
            )}
          </>
        )
      }}
    </Loaded>
  )
}

export function Settings() {
  const { path } = useOrganization()
  const { refresh } = useSession()
  const load = useCallback(() => api<Schemas['Organization']>('GET', path), [path])
  const settings = useLoad(load)
  const [saved, setSaved] = useState(false)
  return (
    <Loaded {...settings}>
      {(organization) => (
        <>
          <dl className="text-sm">
            <dt className="text-slate-600">Organization ID</dt>
            <dd data-testid="slug" className="font-mono">
              {organization.slug}
            </dd>
          </dl>
          <Section title="Name">
            <div className="max-w-sm space-y-4">
              {saved && <Notice kind="success">Saved.</Notice>}
              <Form
                key={organization.name}
                submit="Save name"
                onSubmit={async (values) => {
                  await api('PATCH', path, values)
                  setSaved(true)
                  settings.reload()
                  await refresh()
                }}
              >
                <Field label="Name" name="name" required minLength={2} maxLength={100} defaultValue={organization.name} />
              </Form>
            </div>
          </Section>
          <MonitoringSwitch enabled={organization.monitoring_enabled} reload={settings.reload} />
          <ProcessMonitoring />
          <Section title="Not available yet">
            <p className="max-w-prose text-slate-700">
              Automatic AI diagnosis is off. You will be able to turn it on when it is released.
            </p>
          </Section>
        </>
      )}
    </Loaded>
  )
}
