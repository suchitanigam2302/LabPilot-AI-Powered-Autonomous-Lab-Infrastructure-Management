import { useCallback } from 'react'
import { useParams } from 'react-router'
import { api, listAll, type Page, type Schemas } from '../api/client'
import { UsageHistory } from '../components/Usage'
import { ActionLink, Card, Empty, Facts, Loaded, Notice, PageTitle, Section } from '../components/ui'
import { useLoad } from '../lib/useLoad'
import { usePolling } from '../lib/usePolling'
import { AlertTable } from './Alerts'
import { ComputerTable } from './Computers'
import { HealthCounts, UsageTiles } from './Dashboard'
import { describeHours } from './Labs'
import { useOrganization } from './Organization'

export function LabPage() {
  const { path, overview } = useOrganization()
  const { labId } = useParams()
  const load = useCallback(
    () =>
      Promise.all([
        listAll<Schemas['Lab']>(`${path}/labs`).then((labs) => {
          const lab = labs.find((l) => l.id === labId)
          if (!lab) throw new Error('This lab does not exist, or you cannot access it.')
          return lab
        }),
        listAll<Schemas['Computer']>(`${path}/computers?lab_id=${labId}`),
        api<Page<Schemas['Alert']>>('GET', `${path}/alerts?limit=10&status=open&status=acknowledged&lab_id=${labId}`),
      ]),
    [path, labId],
  )
  const data = useLoad(load)
  usePolling(data.reload)
  const summary = overview.data?.labs.find((lab) => lab.id === labId)
  const outage = overview.data?.outages.find((o) => o.lab_id === labId)
  return (
    <>
      <ActionLink to={`${path}/labs`}>All labs</ActionLink>
      <Loaded {...data}>
        {([lab, computers, alerts]) => (
          <>
            <PageTitle title={lab.name} about={lab.location || undefined} />
            {outage && (
              <div className="mb-6">
                <Notice kind="error">
                  {outage.offline} of {outage.computers} computers are offline. Check the power and the network of the
                  lab first.
                </Notice>
              </div>
            )}
            <Card>
              <Facts
                items={[
                  ['Computers', computers.length],
                  ['Opening hours', describeHours(lab)],
                  ['Time zone', lab.timezone],
                ]}
              />
              {summary && summary.computers > 0 && (
                <div className="mt-6 border-t border-slate-200 pt-5">
                  <HealthCounts counts={summary.health} />
                </div>
              )}
            </Card>
            {computers.length === 0 ? (
              <Section title="Computers">
                <Empty>
                  No computers in this lab yet. Create an enrollment token on the{' '}
                  <ActionLink to={`${path}/computers`}>computers page</ActionLink>.
                </Empty>
              </Section>
            ) : (
              <>
                {summary && (
                  <Section title="Average use now">
                    <UsageTiles usage={summary} />
                  </Section>
                )}
                {alerts.items.length > 0 && (
                  <Section
                    title="Active alerts"
                    action={<ActionLink to={`${path}/alerts?lab=${lab.id}`}>See every alert of this lab</ActionLink>}
                  >
                    <AlertTable
                      alerts={alerts.items}
                      reload={() => {
                        data.reload()
                        overview.reload()
                      }}
                    />
                  </Section>
                )}
                <Section title="Computers">
                  <ComputerTable computers={computers} />
                </Section>
                <UsageHistory title="Average use over time" path={`${path}/dashboard/metrics?lab_id=${lab.id}`} />
              </>
            )}
          </>
        )}
      </Loaded>
    </>
  )
}
