import { useCallback, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { api, listAll, type Schemas } from '../api/client'
import { Badge, SeverityBadge, type Tone } from '../components/Badge'
import {
  ActionButton,
  ActionLink,
  Button,
  Card,
  Empty,
  Field,
  Form,
  Loaded,
  PageTitle,
  Section,
  Select,
  Table,
} from '../components/ui'
import { formatAgo, formatDuration, formatPercent, formatTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { usePages } from '../lib/usePages'
import { usePolling } from '../lib/usePolling'
import { useOrganization } from './Organization'

type Alert = Schemas['Alert']
type Rule = Schemas['AlertRule']
type Metric = Rule['metric']

const metrics: Record<Metric, string> = {
  cpu_percent: 'Processor use',
  memory_percent: 'Memory use',
  disk_max_percent: 'Use of the fullest drive',
  offline: 'Computer offline',
  service_down: 'System service stopped',
}
// Only services that should always run can have a rule. The API checks this too.
const services = [
  ['antimalware_engine', 'Antivirus engine'],
  ['print_spooler', 'Print service (Windows)'],
] as const
const severityNames = { critical: 'Critical', warning: 'Warning', info: 'Information' }
const statuses: Record<Alert['status'], [name: string, tone: Tone]> = {
  open: ['Open', 'warning'],
  acknowledged: ['Someone is on it', 'info'],
  resolved: ['Ended', 'good'],
}
const endings: Record<NonNullable<Alert['resolution']>, string> = {
  recovered: 'The computer recovered',
  rule_changed: 'The rule or the opening hours changed',
  monitoring_off: 'Monitoring was turned off',
  computer_retired: 'The computer was retired',
  lab_outage: 'Part of a lab outage',
}

export function describeRule(rule: Schemas['AlertRuleFields'], service: string | null): string {
  if (rule.metric === 'offline') return `No contact for ${rule.duration_minutes} minutes during opening hours`
  if (rule.metric === 'service_down') return `${service} not running for ${rule.duration_minutes} minutes`
  return (
    `${metrics[rule.metric]} at ${formatPercent(rule.threshold)} or more for ${rule.duration_minutes} minutes, ` +
    `until it is below ${formatPercent(rule.recovery_threshold)}`
  )
}

export function AlertTable({ alerts, reload }: { alerts: Alert[]; reload: () => void }) {
  const { path, isStaff } = useOrganization()
  return (
    <Table head={['Alert', 'Computer or lab', 'Severity', 'Status', 'Started', '']}>
      {alerts.map((alert) => (
        <tr key={alert.id}>
          <td className="min-w-48">
            {alert.computer_id ? (
              <>
                <span className="font-medium">{alert.rule.name}</span>
                <span className="block text-slate-600">
                  {describeRule(alert.rule, alert.service_title)}.
                  {alert.last_value !== null && ` Last reading ${formatPercent(alert.last_value)}.`}
                </span>
              </>
            ) : (
              <>
                <span className="font-medium">Lab outage</span>
                <span className="block text-slate-600">
                  {alert.last_value} computers went silent together. Check the power and the network of the lab first.
                </span>
              </>
            )}
          </td>
          <td>
            {alert.computer_id ? (
              <>
                <Link className="font-medium text-sky-900 underline" to={`${path}/computers/${alert.computer_id}`}>
                  {alert.computer_name}
                </Link>
                <span className="block text-slate-600">{alert.lab_name}</span>
              </>
            ) : (
              <Link className="font-medium text-sky-900 underline" to={`${path}/labs/${alert.lab_id}`}>
                {alert.lab_name}
              </Link>
            )}
          </td>
          <td>
            <SeverityBadge severity={alert.severity} />
          </td>
          <td>
            <Badge tone={statuses[alert.status][1]}>{statuses[alert.status][0]}</Badge>
            {alert.status === 'acknowledged' && alert.acknowledged_by_name && (
              <span className="block text-slate-600">{alert.acknowledged_by_name}</span>
            )}
            {alert.resolution && <span className="block text-slate-600">{endings[alert.resolution]}</span>}
          </td>
          <td className="whitespace-nowrap">
            <time dateTime={alert.opened_at} title={formatTime(alert.opened_at)}>
              {formatAgo(alert.opened_at)}
            </time>
            <span className="block text-slate-600">
              {alert.resolved_at ? 'Lasted' : 'For'} {formatDuration(alert.opened_at, alert.resolved_at)}
            </span>
          </td>
          <td>
            <div className="flex flex-col items-start gap-2">
              {alert.can_acknowledge && (
                <ActionButton
                  action={async () => {
                    await api('POST', `${path}/alerts/${alert.id}/acknowledge`)
                    reload()
                  }}
                >
                  I’m on it
                </ActionButton>
              )}
              {isStaff && alert.computer_id && alert.status !== 'resolved' && (
                <ActionLink to={`${path}/assistant?computer=${alert.computer_id}&alert=${alert.id}`}>
                  Diagnose with AI
                </ActionLink>
              )}
            </div>
          </td>
        </tr>
      ))}
    </Table>
  )
}

const shown = {
  active: '&status=open&status=acknowledged',
  open: '&status=open',
  resolved: '&status=resolved',
  all: '',
}

function AlertList({ query, filtered }: { query: string; filtered: boolean }) {
  const { path, overview } = useOrganization()
  const alerts = usePages<Alert>(`${path}/alerts?limit=50${query}`)
  usePolling(alerts.reload)
  return (
    <Loaded {...alerts}>
      {({ items, more }) =>
        items.length === 0 ? (
          <Empty>
            {filtered
              ? 'No alerts match these filters.'
              : overview.data?.checks_delayed
                ? 'No known alerts.'
                : 'No active alerts. Every monitored computer is within its limits.'}
          </Empty>
        ) : (
          <>
            <AlertTable
              alerts={items}
              reload={() => {
                alerts.reload()
                overview.reload()
              }}
            />
            {more && (
              <Button look="secondary" className="mt-4" onClick={alerts.showOlder}>
                Show older alerts
              </Button>
            )}
          </>
        )
      }
    </Loaded>
  )
}

export function Alerts() {
  const { overview, organization } = useOrganization()
  const [search, setSearch] = useSearchParams()
  const show = (search.get('show') ?? 'active') as keyof typeof shown
  const severity = search.get('severity') ?? ''
  const lab = search.get('lab') ?? ''
  const choose = (name: string, value: string) => {
    setSearch(
      (old) => {
        if (value) old.set(name, value)
        else old.delete(name)
        return old
      },
      { replace: true },
    )
  }
  const query = `${shown[show] ?? shown.active}${severity && `&severity=${encodeURIComponent(severity)}`}${lab && `&lab_id=${encodeURIComponent(lab)}`}`
  return (
    <>
      <PageTitle title="Alerts" about="An alert ends by itself when the computer recovers.">
        {!organization.support_expires_at && (
          <ActionLink look="secondary" to="email">
            My emails
          </ActionLink>
        )}
        <ActionLink look="secondary" to="rules">
          Alert rules
        </ActionLink>
      </PageTitle>
      <Card>
        <div className="mb-6 grid max-w-3xl gap-4 sm:grid-cols-3">
          <Select label="Show" value={show} onChange={(event) => choose('show', event.target.value)}>
            <option value="active">Active</option>
            <option value="open">Not taken yet</option>
            <option value="resolved">Ended</option>
            <option value="all">All</option>
          </Select>
          <Select label="Severity" value={severity} onChange={(event) => choose('severity', event.target.value)}>
            <option value="">Any</option>
            {Object.entries(severityNames).map(([value, name]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
          </Select>
          <Select label="Lab" value={lab} onChange={(event) => choose('lab', event.target.value)}>
            <option value="">All labs</option>
            {overview.data?.labs.map((l) => (
              <option key={l.id} value={l.id}>
                {l.name}
              </option>
            ))}
          </Select>
        </div>
        <AlertList key={query} query={query} filtered={show !== 'active' || !!severity || !!lab} />
      </Card>
    </>
  )
}

function Limits({ rule }: { rule?: Rule }) {
  return (
    <div className="grid grid-cols-2 gap-4">
      <Field
        label="Alert at (%)"
        name="threshold"
        type="number"
        min={1}
        max={100}
        required
        defaultValue={rule?.threshold ?? 90}
      />
      <Field
        label="Ends below (%)"
        name="recovery_threshold"
        type="number"
        min={0}
        max={99}
        required
        defaultValue={rule?.recovery_threshold ?? 80}
      />
    </div>
  )
}

function Common({ rule }: { rule?: Rule }) {
  return (
    <>
      <Field
        label="For at least (minutes)"
        name="duration_minutes"
        type="number"
        min={5}
        max={60}
        required
        defaultValue={rule?.duration_minutes ?? 10}
        hint="Short peaks are normal, so a longer time gives fewer false alerts."
      />
      <Select label="Severity" name="severity" defaultValue={rule?.severity ?? 'warning'}>
        {Object.entries(severityNames).map(([value, name]) => (
          <option key={value} value={value}>
            {name}
          </option>
        ))}
      </Select>
    </>
  )
}

const readLimits = (values: Record<string, string>) => ({
  duration_minutes: Number(values.duration_minutes),
  severity: values.severity,
  ...(values.threshold && {
    threshold: Number(values.threshold),
    recovery_threshold: Number(values.recovery_threshold),
  }),
})

function NewRule({ labs, reload }: { labs: Schemas['Lab'][]; reload: () => void }) {
  const { path, isAdmin } = useOrganization()
  const [metric, setMetric] = useState<Metric>('cpu_percent')
  return (
    <Section title="Add a rule">
      <Form
        className="max-w-md space-y-4"
        submit="Add rule"
        onSubmit={async (values) => {
          await api('POST', `${path}/alert-rules`, {
            name: values.name,
            lab_id: values.lab_id || null,
            metric,
            service_key: values.service_key ?? null,
            ...readLimits(values),
          })
          reload()
        }}
      >
        <Field label="Name" name="name" required maxLength={100} />
        <Select label="Applies to" name="lab_id">
          {isAdmin && <option value="">All labs</option>}
          {labs.map((lab) => (
            <option key={lab.id} value={lab.id}>
              {lab.name}
            </option>
          ))}
        </Select>
        <Select label="Measure" value={metric} onChange={(event) => setMetric(event.target.value as Metric)}>
          {Object.entries(metrics).map(([value, name]) => (
            <option key={value} value={value}>
              {name}
            </option>
          ))}
        </Select>
        {metric === 'service_down' ? (
          <>
            <Select label="Service" name="service_key">
              {services.map(([value, name]) => (
                <option key={value} value={value}>
                  {name}
                </option>
              ))}
            </Select>
            <p className="text-sm text-slate-600">Works only while system process monitoring includes this service.</p>
          </>
        ) : (
          metric !== 'offline' && <Limits />
        )}
        <Common />
      </Form>
    </Section>
  )
}

export function AlertRules() {
  const { path } = useOrganization()
  const load = useCallback(
    () => Promise.all([api<Rule[]>('GET', `${path}/alert-rules`), listAll<Schemas['Lab']>(`${path}/labs`)]),
    [path],
  )
  const data = useLoad(load)
  const [editing, setEditing] = useState<string>()
  return (
    <>
      <ActionLink to="..">Back to alerts</ActionLink>
      <PageTitle
        title="Alert rules"
        about="Changing a rule ends its active alerts. They open again within a minute if the new rule still applies."
      />
      <Loaded {...data}>
        {([rules, labs]) => {
          const manageable = labs.filter((lab) => lab.can_update)
          return (
            <>
              <Card>
                {rules.length === 0 ? (
                  <Empty>There are no rules, so no alerts can open.</Empty>
                ) : (
                  <Table head={['Rule', 'Applies to', 'Severity', 'Status', 'Active alerts', '']}>
                    {rules.map((rule) =>
                      editing === rule.id ? (
                        <tr key={rule.id}>
                          <td colSpan={6}>
                            <Form
                              className="max-w-md space-y-4"
                              submit="Save rule"
                              onSubmit={async (values) => {
                                await api('PATCH', `${path}/alert-rules/${rule.id}`, {
                                  name: values.name,
                                  ...readLimits(values),
                                })
                                setEditing(undefined)
                                data.reload()
                              }}
                            >
                              <Field label="Name" name="name" required maxLength={100} defaultValue={rule.name} />
                              {rule.threshold !== null && <Limits rule={rule} />}
                              <Common rule={rule} />
                            </Form>
                            <Button look="secondary" className="mt-3" onClick={() => setEditing(undefined)}>
                              Cancel
                            </Button>
                          </td>
                        </tr>
                      ) : (
                        <tr key={rule.id}>
                          <td className="min-w-48">
                            <span className="font-medium">{rule.name}</span>
                            <span className="block text-slate-600">{describeRule(rule, rule.service_title)}.</span>
                          </td>
                          <td>{rule.lab_name ?? 'All labs'}</td>
                          <td>
                            <SeverityBadge severity={rule.severity} />
                          </td>
                          <td>{rule.enabled ? 'On' : 'Off'}</td>
                          <td className="tabular-nums">{rule.active_alerts}</td>
                          <td>
                            {rule.can_manage && (
                              <div className="flex flex-wrap gap-2">
                                <Button
                                  look="secondary"
                                  aria-label={`Edit ${rule.name}`}
                                  onClick={() => setEditing(rule.id)}
                                >
                                  Edit
                                </Button>
                                <ActionButton
                                  label={`Turn ${rule.enabled ? 'off' : 'on'} ${rule.name}`}
                                  action={async () => {
                                    await api('PATCH', `${path}/alert-rules/${rule.id}`, { enabled: !rule.enabled })
                                    data.reload()
                                  }}
                                >
                                  {rule.enabled ? 'Turn off' : 'Turn on'}
                                </ActionButton>
                                <ActionButton
                                  look="danger"
                                  label={`Delete ${rule.name}`}
                                  confirm={`Delete the rule ${rule.name}? Its old alerts stay in the history.`}
                                  action={async () => {
                                    await api('DELETE', `${path}/alert-rules/${rule.id}`)
                                    data.reload()
                                  }}
                                >
                                  Delete
                                </ActionButton>
                              </div>
                            )}
                          </td>
                        </tr>
                      ),
                    )}
                  </Table>
                )}
              </Card>
              {manageable.length > 0 && <NewRule labs={manageable} reload={data.reload} />}
            </>
          )
        }}
      </Loaded>
    </>
  )
}
