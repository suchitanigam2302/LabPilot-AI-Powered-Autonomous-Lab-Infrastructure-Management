import { useCallback, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { api, listAll, type Schemas } from '../api/client'
import { HealthBadge } from '../components/Health'
import { PercentChart } from '../components/PercentChart'
import { ActionButton, Button, Field, Form, Loaded, Notice, Section, Select, Table } from '../components/ui'
import { formatAgo, formatBytes, formatPercent, formatTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { usePolling } from '../lib/usePolling'
import { ComputerMaintenance } from './Maintenance'
import { useOrganization } from './Organization'

type Detail = Schemas['ComputerDetail']
type Finding = Schemas['Finding']
type Series = Schemas['MetricSeries']

const periods = [
  ['24h', 'Last 24 hours'],
  ['7d', 'Last 7 days'],
  ['30d', 'Last 30 days'],
  ['90d', 'Last 90 days'],
] as const
const measures = [
  ['cpu', 'Processor'],
  ['memory', 'Memory'],
  ['disk', 'Fullest drive'],
] as const
const states = {
  running: 'Running',
  stopped: 'Not running',
  disabled: 'Turned off on this computer',
  not_installed: 'Not installed',
}
const driveName = (name: string) =>
  name === 'system' ? 'System drive' : `Data drive ${name.replace('data_', '')}`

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

function Charts() {
  const path = useComputerPath()
  const [period, setPeriod] = useState<string>('24h')
  const load = useCallback(() => api<Series>('GET', `${path}/metrics?period=${period}`), [path, period])
  const series = useLoad(load)
  usePolling(series.reload, 60)
  return (
    <Section title="History">
      <div className="max-w-xs">
        <Select label="Period" value={period} onChange={(event) => setPeriod(event.target.value)}>
          {periods.map(([value, name]) => (
            <option key={value} value={value}>
              {name}
            </option>
          ))}
        </Select>
      </div>
      <Loaded {...series}>
        {(data) => {
          const points = data.points.map((p) => ({ ...p, time: Date.parse(p.at) }))
          return (
            <>
              {measures.map(([key, title]) => (
                <PercentChart
                  key={key}
                  title={title}
                  start={Date.parse(data.start)}
                  end={Date.parse(data.end)}
                  step={data.step_seconds * 1000}
                  points={points.map((p) => ({ at: p.time, value: p[key] }))}
                />
              ))}
              <details className="mt-4 text-sm">
                <summary className="cursor-pointer font-medium">Show as a table</summary>
                <div className="mt-3 max-h-96 overflow-y-auto">
                  <Table head={['Time', ...measures.map(([, title]) => title)]}>
                    {data.points.toReversed().map((p) => (
                      <tr key={p.at}>
                        <td>{formatTime(p.at)}</td>
                        {measures.map(([key]) => (
                          <td key={key}>{formatPercent(p[key])}</td>
                        ))}
                      </tr>
                    ))}
                  </Table>
                </div>
              </details>
            </>
          )
        }}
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
  const path = useComputerPath()
  const load = useCallback(() => api<Detail>('GET', path), [path])
  const detail = useLoad(load)
  usePolling(detail.reload)
  return (
    <>
      <Link to=".." relative="path" className="text-sm underline">
        All computers
      </Link>
      <Loaded {...detail}>
        {(computer) => {
          const open = computer.findings.filter((f) => !f.resolved_at)
          const ended = computer.findings.filter((f) => f.resolved_at)
          return (
            <>
              <div className="mt-3 flex flex-wrap items-center gap-4">
                <h2 className="text-xl font-semibold">{computer.name}</h2>
                <HealthBadge health={computer.health} />
                <Link to="report" className="ml-auto text-sm font-medium text-sky-900 underline">
                  Diagnostic report
                </Link>
              </div>
              <dl className="mt-4 grid gap-x-8 gap-y-3 text-sm sm:grid-cols-3 [&_dt]:text-slate-600">
                {[
                  ['Lab', computer.lab_name],
                  ['Computer name', computer.hostname],
                  ['System', computer.os_version],
                  ['Processor cores', computer.cpu_cores ?? 'Not reported yet'],
                  ['Memory', computer.memory_bytes ? formatBytes(computer.memory_bytes) : 'Not reported yet'],
                  ['Last seen', formatAgo(computer.last_seen_at)],
                  ['Last started', computer.boot_time ? formatTime(computer.boot_time) : 'Not reported yet'],
                  ['Agent version', computer.agent_version],
                  ['Maintenance program', computer.executor_version ?? 'Not installed'],
                ].map(([name, value]) => (
                  <div key={name}>
                    <dt>{name}</dt>
                    <dd>{value}</dd>
                  </div>
                ))}
              </dl>
              {open.length > 0 && (
                <Section title="Needs attention">
                  <Findings findings={open} />
                </Section>
              )}
              <Charts />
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
  const load = useCallback(
    () => api<Schemas['DiagnosticReport']>('GET', `${path}/diagnostic-report`),
    [path],
  )
  const report = useLoad(load)
  return (
    <Loaded {...report}>
      {(data) => (
        <article>
          <div className="flex flex-wrap items-center gap-4">
            <h2 className="text-xl font-semibold">Diagnostic report: {data.computer.name}</h2>
            <HealthBadge health={data.computer.health} />
          </div>
          <p className="mt-2 text-sm text-slate-600">
            {data.computer.lab_name}, {data.computer.os_version}. Created {formatTime(data.generated_at)} from the last{' '}
            {data.period_hours} hours, using fixed rules without AI.
          </p>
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
