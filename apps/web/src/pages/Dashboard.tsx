import { useCallback } from 'react'
import { Link } from 'react-router'
import { api, type Page, type Schemas } from '../api/client'
import { HealthBadge, healthLabels, type Health } from '../components/Health'
import { Meter, Tile, UsageHistory } from '../components/Usage'
import { ActionLink, Card, Empty, Loaded, Notice, PageTitle, Section, Table } from '../components/ui'
import { formatAgo, formatPercent, formatTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { usePolling } from '../lib/usePolling'
import { AlertTable } from './Alerts'
import { RequestTable } from './Maintenance'
import { useOrganization } from './Organization'

type LabSummary = Schemas['LabSummary']
const order = Object.keys(healthLabels) as Health[]
const byOrder = (counts: Schemas['HealthCount'][]) =>
  counts.toSorted((a, b) => order.indexOf(a.health) - order.indexOf(b.health))

export function HealthCounts({ counts, to }: { counts: Schemas['HealthCount'][]; to?: string }) {
  return (
    <ul aria-label="Health" className="flex flex-wrap gap-x-6 gap-y-3 text-sm">
      {byOrder(counts).map(({ health, count }) => {
        const content = (
          <>
            <strong className="text-xl tabular-nums">{count}</strong> <HealthBadge health={health} />
          </>
        )
        return (
          <li key={health}>
            {to ? (
              <Link className="flex items-center gap-2 hover:underline" to={`${to}health=${health}`}>
                {content}
              </Link>
            ) : (
              <span className="flex items-center gap-2">{content}</span>
            )}
          </li>
        )
      })}
    </ul>
  )
}

/** Current averages. They use only computers that reported in the last 10 minutes. */
export function UsageTiles({
  usage,
}: {
  usage: Pick<LabSummary, 'cpu_percent' | 'memory_percent' | 'disk_max_percent'>
}) {
  return (
    <div className="grid grid-cols-1 gap-6 sm:grid-cols-3">
      {(
        [
          ['Processor', usage.cpu_percent],
          ['Memory', usage.memory_percent],
          ['Fullest drive', usage.disk_max_percent],
        ] as const
      ).map(([label, value]) => (
        <div key={label}>
          <Tile label={label} value={formatPercent(value)} />
          <div aria-hidden="true" className="mt-2 h-2 rounded-full bg-slate-200">
            <div className="h-full rounded-full bg-[#257de0]" style={{ width: `${value ?? 0}%` }} />
          </div>
        </div>
      ))}
    </div>
  )
}

function LabTable({ labs }: { labs: LabSummary[] }) {
  const { path } = useOrganization()
  return (
    <Table head={['Lab', 'Computers', 'Health', 'Processor', 'Memory', 'Fullest drive', 'Alerts']}>
      {labs.map((lab) => (
        <tr key={lab.id}>
          <td>
            <Link className="font-medium text-sky-900 underline" to={`${path}/labs/${lab.id}`}>
              {lab.name}
            </Link>
          </td>
          <td className="tabular-nums">{lab.computers}</td>
          <td>
            {lab.computers === 0 ? (
              <span className="text-slate-600">No computers</span>
            ) : (
              byOrder(lab.health)
                .map(({ health, count }) => `${count} ${healthLabels[health].name.toLowerCase()}`)
                .join(', ')
            )}
          </td>
          <td>
            <Meter value={lab.cpu_percent} />
          </td>
          <td>
            <Meter value={lab.memory_percent} />
          </td>
          <td>
            <Meter value={lab.disk_max_percent} />
          </td>
          <td className="tabular-nums">{lab.active_alerts}</td>
        </tr>
      ))}
    </Table>
  )
}

/** Without opening hours, a computer that is switched off looks the same as a broken one. */
function HoursMissing({ labs }: { labs: LabSummary[] }) {
  const { path, isAdmin } = useOrganization()
  const names = labs.filter((lab) => lab.computers > 0 && !lab.hours_known).map((lab) => lab.name)
  if (names.length === 0) return null
  return (
    <div className="mb-6">
      <Notice kind="info">
        Offline alerts are off for {names.join(', ')}, because nobody has set the opening hours.{' '}
        {isAdmin && <ActionLink to={`${path}/labs`}>Set opening hours</ActionLink>}
      </Notice>
    </div>
  )
}

function FirstSteps() {
  const { path, isAdmin, overview } = useOrganization()
  const hasLabs = !!overview.data?.labs.length
  return (
    <Card>
      <h2 className="text-lg font-semibold">{isAdmin ? 'Set up monitoring' : 'Nothing to show yet'}</h2>
      {isAdmin ? (
        <ol className="mt-3 list-decimal space-y-2 pl-5">
          <li>{hasLabs ? 'You have added a lab.' : <ActionLink to={`${path}/labs`}>Add your first lab</ActionLink>}</li>
          <li>
            {hasLabs ? (
              <ActionLink to={`${path}/computers`}>Create an enrollment token</ActionLink>
            ) : (
              'Create an enrollment token for the lab'
            )}
          </li>
          <li>Install the agent on each computer with that token. Readings appear here within a minute or two.</li>
        </ol>
      ) : (
        <p className="mt-2 max-w-prose text-slate-700">
          No computer reports to the labs that you can see. An administrator can add computers.
        </p>
      )}
    </Card>
  )
}

function Recent() {
  const { path, overview } = useOrganization()
  const load = useCallback(
    () =>
      Promise.all([
        api<Page<Schemas['Alert']>>('GET', `${path}/alerts?limit=5&status=open&status=acknowledged`),
        api<Page<Schemas['ActionRequest']>>('GET', `${path}/action-requests?limit=5`),
      ]),
    [path],
  )
  const recent = useLoad(load)
  usePolling(recent.reload)
  const refresh = () => {
    recent.reload()
    overview.reload()
  }
  return (
    <>
      <Section title="Newest alerts" action={<ActionLink to={`${path}/alerts`}>See every alert</ActionLink>}>
        <Loaded {...recent}>
          {([alerts]) =>
            alerts.items.length ? (
              <AlertTable alerts={alerts.items} reload={refresh} />
            ) : (
              <Empty>No active alerts.</Empty>
            )
          }
        </Loaded>
      </Section>
      <Section
        title="Newest maintenance requests"
        action={<ActionLink to={`${path}/maintenance`}>See every request</ActionLink>}
      >
        <Loaded {...recent}>
          {([, requests]) =>
            requests.items.length ? <RequestTable requests={requests.items} /> : <Empty>No requests yet.</Empty>
          }
        </Loaded>
      </Section>
    </>
  )
}

export function Dashboard() {
  const { path, overview } = useOrganization()
  return (
    <>
      <PageTitle
        title="Dashboard"
        about={
          overview.data && `Updated ${formatTime(overview.data.generated_at)}. Refreshes by itself every 30 seconds.`
        }
      />
      <Loaded {...overview}>
        {(data) => (
          <>
            {!data.monitoring_enabled && (
              <div className="mb-6">
                <Notice kind="info">Monitoring is off for this organization, so no new readings arrive.</Notice>
              </div>
            )}
            {data.outages.map((outage) => (
              <div key={outage.lab_id} className="mb-6">
                <Notice kind="error">
                  <strong>{outage.lab_name}:</strong> {outage.offline} of {outage.computers} computers are offline.
                  Check the power and the network of the lab first.
                </Notice>
              </div>
            ))}
            <HoursMissing labs={data.labs} />
            {data.computers === 0 ? (
              <FirstSteps />
            ) : (
              <>
                <Card>
                  <div className="grid grid-cols-2 gap-6 lg:grid-cols-4">
                    <Tile label="Computers" value={data.computers} note={`${data.reporting} sent data recently`} />
                    <Tile
                      label="Active alerts"
                      value={data.alerts.critical + data.alerts.warning + data.alerts.info}
                      note={`${data.alerts.critical} critical, ${data.alerts.warning} warning`}
                    />
                    <Tile
                      label="Waiting for approval"
                      value={data.pending_requests}
                      note={`${data.pending_for_you} for you to decide`}
                    />
                    <Tile label="Actions in progress" value={data.running_actions} />
                  </div>
                  <div className="mt-6 border-t border-slate-200 pt-5">
                    <HealthCounts counts={data.health} to={`${path}/computers?`} />
                  </div>
                </Card>
                <Section title="Average use now">
                  <UsageTiles usage={data} />
                  <p className="mt-4 text-sm text-slate-600">
                    From {data.reporting} {data.reporting === 1 ? 'computer' : 'computers'} with a reading in the last
                    10 minutes.
                  </p>
                </Section>
                <Section title="Needs attention">
                  {data.attention.length ? (
                    <Table head={['Computer', 'Health', 'Processor', 'Memory', 'Fullest drive', 'Last seen']}>
                      {data.attention.map((computer) => (
                        <tr key={computer.id}>
                          <td>
                            <Link
                              className="font-medium text-sky-900 underline"
                              to={`${path}/computers/${computer.id}`}
                            >
                              {computer.name}
                            </Link>
                            <span className="block text-slate-600">{computer.lab_name}</span>
                          </td>
                          <td>
                            <HealthBadge health={computer.health} />
                          </td>
                          <td>
                            <Meter value={computer.latest?.cpu_percent} />
                          </td>
                          <td>
                            <Meter value={computer.latest?.memory_percent} />
                          </td>
                          <td>
                            <Meter value={computer.latest?.disk_max_percent} />
                          </td>
                          <td className="whitespace-nowrap">{formatAgo(computer.last_seen_at)}</td>
                        </tr>
                      ))}
                    </Table>
                  ) : (
                    <Empty>{data.checks_delayed ? 'No known problems.' : 'No computer has a problem.'}</Empty>
                  )}
                </Section>
                <Section title="Labs">
                  <LabTable labs={data.labs} />
                </Section>
                <Recent />
                <UsageHistory title="Average use over time" path={`${path}/dashboard/metrics`} />
              </>
            )}
          </>
        )}
      </Loaded>
    </>
  )
}
