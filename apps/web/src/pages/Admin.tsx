import { useCallback, useState } from 'react'
import { api, type Schemas } from '../api/client'
import {
  ActionLink,
  Button,
  Card,
  Empty,
  Field,
  Form,
  Loaded,
  Notice,
  PageTitle,
  Section,
  Select,
  Table,
} from '../components/ui'
import { formatTime, humanize, roleNames } from '../lib/format'
import { useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { usePages } from '../lib/usePages'
import { MonitoringSwitch, ProcessMonitoring } from './Monitoring'
import { useOrganization } from './Organization'

type AuditEvent = Schemas['AuditEvent']

function describeActor(event: AuditEvent): string {
  if (event.actor_type === 'ai') return `AI, for ${event.actor_name ?? 'a former member'}`
  if (event.actor_type === 'agent') return 'Computer'
  const role = event.actor_type === 'support' ? 'Support staff' : roleNames[event.actor_role as keyof typeof roleNames]
  return [event.actor_name ?? 'System', role].filter(Boolean).join(', ')
}

const categories = {
  user: 'Sign-in',
  organization: 'Organization',
  member: 'People',
  invitation: 'Invitations',
  lab: 'Labs',
  computer: 'Computers',
  enrollment_token: 'Enrollment tokens',
  monitoring: 'Monitoring switch',
  process_monitoring: 'System process monitoring',
  alert: 'Alerts',
  alert_rule: 'Alert rules',
  diagnosis: 'AI diagnoses',
  ai_settings: 'AI settings',
  action: 'Maintenance requests',
  action_policy: 'Allowed actions',
  maintenance: 'Maintenance switch',
  mcp_access: 'AI client switch',
  mcp_session: 'AI client tokens',
  mcp: 'AI client calls',
  support: 'Support access',
}

const readable = (value: unknown) =>
  typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value)

function AuditTable({ category }: { category: string }) {
  const { path } = useOrganization()
  const events = usePages<AuditEvent>(`${path}/audit-events?limit=50${category && `&category=${category}`}`)
  return (
    <Loaded {...events}>
      {({ items, more }) =>
        items.length === 0 ? (
          <Empty>No events of this kind.</Empty>
        ) : (
          <>
            <Table head={['Time', 'Who', 'Event', 'Details']}>
              {items.map((event) => (
                <tr key={event.seq}>
                  <td className="whitespace-nowrap">{formatTime(event.occurred_at)}</td>
                  <td>{describeActor(event)}</td>
                  <td className="font-mono">{event.event_type}</td>
                  <td className="max-w-md text-xs">
                    <ul>
                      {Object.entries(event.data ?? {})
                        .filter(([, value]) => value !== null)
                        .map(([name, value]) => (
                          <li key={name} className="break-words">
                            <span className="text-slate-600">{humanize(name)}:</span> {readable(value)}
                          </li>
                        ))}
                    </ul>
                  </td>
                </tr>
              ))}
            </Table>
            {more && (
              <Button look="secondary" className="mt-4" onClick={events.showOlder}>
                Show older events
              </Button>
            )}
          </>
        )
      }
    </Loaded>
  )
}

export function AuditLog() {
  const [category, setCategory] = useState('')
  return (
    <>
      <PageTitle
        title="Audit log"
        about="Everything that people, AI clients and computers did here. Entries cannot be changed."
      />
      <Card>
        <div className="mb-6 max-w-xs">
          <Select label="Show" value={category} onChange={(event) => setCategory(event.target.value)}>
            <option value="">Everything</option>
            {Object.entries(categories).map(([value, name]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
          </Select>
        </div>
        <AuditTable key={category} category={category} />
      </Card>
    </>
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
          <PageTitle title="Settings" />
          <Card>
            <dl className="text-sm">
              <dt className="text-slate-600">Organization ID</dt>
              <dd data-testid="slug" className="font-mono">
                {organization.slug}
              </dd>
            </dl>
          </Card>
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
                <Field
                  label="Name"
                  name="name"
                  required
                  minLength={2}
                  maxLength={100}
                  defaultValue={organization.name}
                />
              </Form>
            </div>
          </Section>
          <MonitoringSwitch enabled={organization.monitoring_enabled} reload={settings.reload} />
          <ProcessMonitoring />
          <Section title="Other settings">
            <ul className="space-y-3">
              <li>
                <ActionLink to={`${path}/assistant/settings`}>AI diagnosis</ActionLink>
                <p className="text-sm text-slate-600">
                  {organization.ai_diagnosis_enabled ? 'On.' : 'Off.'} What is shared, and how many diagnoses a day.
                </p>
              </li>
              <li>
                <ActionLink to={`${path}/maintenance/settings`}>Maintenance actions</ActionLink>
                <p className="text-sm text-slate-600">Which actions people may request, and who approves them.</p>
              </li>
              <li>
                <ActionLink to={`${path}/alerts/rules`}>Alert rules</ActionLink>
                <p className="text-sm text-slate-600">When a computer needs attention.</p>
              </li>
            </ul>
          </Section>
        </>
      )}
    </Loaded>
  )
}
