import { useCallback } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { api, listAll, type Page, type Schemas } from '../api/client'
import { HealthBadge } from '../components/Health'
import { Tile, UsageHistory } from '../components/Usage'
import {
  ActionButton,
  ActionLink,
  Button,
  Card,
  Empty,
  Facts,
  Field,
  Form,
  Loaded,
  Notice,
  PageTitle,
  Section,
  Select,
  Table,
} from '../components/ui'
import { formatAgo, formatBytes, formatPercent, formatTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { usePolling } from '../lib/usePolling'
import { AlertTable } from './Alerts'
import { Diagnoses } from './Assistant'
import { ComputerMaintenance } from './Maintenance'
import { useOrganization } from './Organization'

type Detail = Schemas['ComputerDetail']
type Finding = Schemas['Finding']

const states = {
  running: 'Running',
  stopped: 'Not running',
  disabled: 'Turned off on this computer',
  not_installed: 'Not installed',
}
const driveName = (name: string) => (name === 'system' ? 'System drive' : `Data drive ${name.replace('data_', '')}`)

function useComputerPath() {
  const { path } = useOrganization()
  const { computerId } = useParams()
  return `${path}/computers/${computerId}`
}

function Findings({ findings }: { findings: Finding[] }) {
  return (
    <ul className="space-y-6">
      {findings.map((finding) => (
        <li key={finding.kind + finding.opened_at} className="max-w-prose">
          <h3 className="flex flex-wrap items-center gap-3 font-medium">
            {finding.title} <HealthBadge health={finding.severity} />
          </h3>
          <p className="mt-1 text-slate-700">
            {finding.explanation} Since {formatTime(finding.opened_at)}
            {finding.value !== null && `, last reading ${formatPercent(finding.value)}`}.
          </p>
          <ul className="mt-2 list-disc space-y-1 pl-5">
            {finding.steps.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ul>
        </li>
      ))}
    </ul>
  )
}

function ComputerAlerts({ computerId }: { computerId: string }) {
  const { path, overview } = useOrganization()
  const load = useCallback(
    () => api<Page<Schemas['Alert']>>('GET', `${path}/alerts?limit=10&computer_id=${computerId}`),
    [path, computerId],
  )
  const alerts = useLoad(load)
  usePolling(alerts.reload)
  return (
    <Section title="Alerts">
      <Loaded {...alerts}>
        {({ items }) =>
          items.length ? (
            <AlertTable
              alerts={items}
              reload={() => {
                alerts.reload()
                overview.reload()
              }}
            />
          ) : (
            <Empty>No alerts yet.</Empty>
          )
        }
      </Loaded>
    </Section>
  )
}

function Manage({ computer, reload }: { computer: Detail; reload: () => void }) {
  const { path: organization } = useOrganization()
  const path = useComputerPath()
  const navigate = useNavigate()
  const load = useCallback(() => listAll<Schemas['Lab']>(`${organization}/labs`), [organization])
  const labs = useLoad(load)
  return (
    <Section title="Manage">
      <Loaded {...labs}>
        {(items) => (
          <Form
            key={`${computer.display_name}${computer.lab_id}`}
            className="max-w-sm space-y-4"
            submit="Save changes"
            onSubmit={async (values) => {
              await api('PATCH', path, values)
              reload()
            }}
          >
            <Field
              label="Name"
              name="display_name"
              maxLength={100}
              defaultValue={computer.display_name ?? ''}
              hint={`Leave empty to use ${computer.hostname}.`}
            />
            <Select label="Lab" name="lab_id" defaultValue={computer.lab_id}>
              {items
                .filter((lab) => lab.can_update)
                .map((lab) => (
                  <option key={lab.id} value={lab.id}>
                    {lab.name}
                  </option>
                ))}
            </Select>
          </Form>
        )}
      </Loaded>
      <div className="mt-6">
        <ActionButton
          look="danger"
          confirm={`Retire ${computer.name}? Monitoring stops, and the computer must be enrolled again to return.`}
          action={async () => {
            await api('POST', `${path}/retire`)
            await navigate('..', { relative: 'path' })
          }}
        >
          Retire computer
        </ActionButton>
      </div>
    </Section>
  )
}

export function Computer() {
  const { path: organization } = useOrganization()
  const path = useComputerPath()
  const load = useCallback(() => api<Detail>('GET', path), [path])
  const detail = useLoad(load)
  usePolling(detail.reload)
  return (
    <>
      <ActionLink to={`${organization}/computers`}>All computers</ActionLink>
      <Loaded {...detail}>
        {(computer) => {
          const open = computer.findings.filter((f) => !f.resolved_at)
          const ended = computer.findings.filter((f) => f.resolved_at)
          return (
            <>
              <PageTitle title={computer.name} about={<HealthBadge health={computer.health} />}>
                <ActionLink look="secondary" to="report">
                  Diagnostic report
                </ActionLink>
                {computer.can_request_actions && (
                  <ActionLink look="primary" to={`${organization}/assistant?computer=${computer.id}`}>
                    Diagnose with AI
                  </ActionLink>
                )}
              </PageTitle>
              <Card>
                <div className="mb-6 grid grid-cols-1 gap-6 border-b border-slate-200 pb-6 sm:grid-cols-3">
                  <Tile label="Processor" value={formatPercent(computer.latest?.cpu_percent)} />
                  <Tile label="Memory" value={formatPercent(computer.latest?.memory_percent)} />
                  <Tile label="Fullest drive" value={formatPercent(computer.latest?.disk_max_percent)} />
                </div>
                <Facts
                  items={[
                    ['Reading from', computer.latest ? formatTime(computer.latest.ts) : 'No reading yet'],
                    ['Lab', computer.lab_name],
                    ['Computer name', computer.hostname],
                    ['System', computer.os_version],
                    ['Processor cores', computer.cpu_cores ?? 'Not reported yet'],
                    ['Memory', computer.memory_bytes ? formatBytes(computer.memory_bytes) : 'Not reported yet'],
                    ['Last seen', formatAgo(computer.last_seen_at)],
                    ['Last started', computer.boot_time ? formatTime(computer.boot_time) : 'Not reported yet'],
                    ['Agent version', computer.agent_version],
                    ['Maintenance program', computer.executor_version ?? 'Not installed'],
                  ]}
                />
              </Card>
              {open.length > 0 && (
                <Section title="Needs attention">
                  <Findings findings={open} />
                </Section>
              )}
              <ComputerAlerts computerId={computer.id} />
              <UsageHistory path={`${path}/metrics`} />
              {computer.drives.length > 0 && (
                <Section title="Drives">
                  <Table head={['Drive', 'Used', 'Free', 'Size']}>
                    {computer.drives.map((drive) => (
                      <tr key={drive.name}>
                        <td>{driveName(drive.name)}</td>
                        <td>{formatPercent(100 * (1 - drive.free_bytes / drive.total_bytes))}</td>
                        <td>{formatBytes(drive.free_bytes)}</td>
                        <td>{formatBytes(drive.total_bytes)}</td>
                      </tr>
                    ))}
                  </Table>
                </Section>
              )}
              {computer.processes_at && (
                <Section title="System processes">
                  <Table head={['Process', 'State', 'Processor', 'Memory']}>
                    {computer.processes.map((process) => (
                      <tr key={process.process_key}>
                        <td>{process.title}</td>
                        <td>{states[process.state]}</td>
                        <td>{process.cpu_percent == null ? '–' : `${process.cpu_percent}%`}</td>
                        <td>{process.memory_bytes == null ? '–' : formatBytes(process.memory_bytes)}</td>
                      </tr>
                    ))}
                  </Table>
                  <p className="mt-2 text-sm text-slate-600">Updated {formatAgo(computer.processes_at)}.</p>
                </Section>
              )}
              {ended.length > 0 && (
                <Section title="Ended in the last 7 days">
                  <Table head={['Problem', 'Started', 'Ended']}>
                    {ended.map((finding) => (
                      <tr key={finding.kind + finding.opened_at}>
                        <td>{finding.title}</td>
                        <td>{formatTime(finding.opened_at)}</td>
                        <td>{finding.resolved_at && formatTime(finding.resolved_at)}</td>
                      </tr>
                    ))}
                  </Table>
                </Section>
              )}
              <Section title="AI diagnoses">
                <Diagnoses computerId={computer.id} />
              </Section>
              <ComputerMaintenance computer={computer} />
              {computer.can_manage && <Manage computer={computer} reload={detail.reload} />}
            </>
          )
        }}
      </Loaded>
    </>
  )
}

export function Report() {
  const path = useComputerPath()
  const load = useCallback(() => api<Schemas['DiagnosticReport']>('GET', `${path}/diagnostic-report`), [path])
  const report = useLoad(load)
  return (
    <Loaded {...report}>
      {(data) => (
        <article>
          <PageTitle
            title={`Diagnostic report: ${data.computer.name}`}
            about={`${data.computer.lab_name}, ${data.computer.os_version}. Created ${formatTime(data.generated_at)} from the last ${data.period_hours} hours, using fixed rules without AI.`}
          >
            <HealthBadge health={data.computer.health} />
          </PageTitle>
          <div className="mt-4">
            <Notice kind="info">{data.summary}</Notice>
          </div>
          {data.findings.length > 0 && (
            <Section title="Findings and next steps">
              <Findings findings={data.findings} />
            </Section>
          )}
          {data.metrics.length > 0 && (
            <Section title="Readings">
              <Table head={['Measure', 'Average', 'Below this 95% of the time', 'Highest']}>
                {data.metrics.map((metric) => (
                  <tr key={metric.title}>
                    <td>{metric.title}</td>
                    <td>{formatPercent(metric.average)}</td>
                    <td>{formatPercent(metric.p95)}</td>
                    <td>{formatPercent(metric.highest)}</td>
                  </tr>
                ))}
              </Table>
            </Section>
          )}
          {data.recent_findings.length > 0 && (
            <Section title="Ended in the last 7 days">
              <ul className="list-disc pl-5">
                {data.recent_findings.map((finding) => (
                  <li key={finding.kind + finding.opened_at}>
                    {finding.title}, {formatTime(finding.opened_at)}
                  </li>
                ))}
              </ul>
            </Section>
          )}
          <Section title="Limits of this report">
            <ul className="list-disc space-y-1 pl-5">
              {data.limitations.map((limit) => (
                <li key={limit}>{limit}</li>
              ))}
            </ul>
          </Section>
          <div className="mt-8 flex gap-3 print:hidden">
            <Button onClick={() => window.print()}>Print or save as PDF</Button>
            <Link className="self-center text-sm underline" to=".." relative="path">
              Back to the computer
            </Link>
          </div>
        </article>
      )}
    </Loaded>
  )
}
