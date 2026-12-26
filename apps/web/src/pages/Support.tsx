import { useCallback, useState } from 'react'
import { api, listAll, type Schemas } from '../api/client'
import {
  ActionButton,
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
import { formatMinutes, formatTime } from '../lib/format'
import { useMe, useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { useOrganization } from './Organization'

const durations = [15, 30, 60, 120, 240, 480]
const statusNames: Record<Schemas['OrgSupportGrant']['status'], string> = {
  pending: 'Waiting for a decision',
  approved: 'Active',
  denied: 'Denied',
  revoked: 'Ended by an administrator',
  expired: 'Expired',
}

/** For the college: decide who from our support team may look, and for how long. */
export function SupportAccess() {
  const { path } = useOrganization()
  const { confirmed } = useSession()
  const load = useCallback(() => listAll<Schemas['OrgSupportGrant']>(`${path}/support-access`), [path])
  const grants = useLoad(load)
  return (
    <>
      <PageTitle
        title="Support access"
        about="Support staff cannot see this organization unless you approve a request. Approved access is read-only, ends by itself, and is recorded in the audit log."
      />
      <Card>
        <Loaded {...grants}>
          {(items) =>
            items.length === 0 ? (
              <Empty>No one has asked for access.</Empty>
            ) : (
              <Table head={['Person', 'Reason', 'Status', '']}>
                {items.map((grant) => (
                  <tr key={grant.id}>
                    <td>
                      <span className="font-medium">{grant.support_name}</span>
                      <span className="block text-slate-600">{grant.support_email}</span>
                    </td>
                    <td className="max-w-sm">
                      {grant.reason}
                      <span className="block text-slate-600">
                        Asked for {formatMinutes(grant.requested_minutes)} on {formatTime(grant.created_at)}
                      </span>
                    </td>
                    <td>
                      {statusNames[grant.status]}
                      {grant.status === 'approved' && grant.expires_at && (
                        <span className="block text-slate-600">Until {formatTime(grant.expires_at)}</span>
                      )}
                    </td>
                    <td>
                      {grant.status === 'pending' && (
                        <div className="space-y-3">
                          <Form
                            submit="Approve"
                            onSubmit={async (values) => {
                              await confirmed(() =>
                                api('POST', `${path}/support-access/${grant.id}/approve`, {
                                  minutes: Number(values.minutes),
                                }),
                              )
                              grants.reload()
                            }}
                          >
                            <Select label="Allow for" name="minutes" defaultValue={grant.requested_minutes}>
                              {durations
                                .filter((minutes) => minutes <= grant.requested_minutes)
                                .map((minutes) => (
                                  <option key={minutes} value={minutes}>
                                    {formatMinutes(minutes)}
                                  </option>
                                ))}
                            </Select>
                          </Form>
                          <ActionButton
                            action={async () => {
                              await api('POST', `${path}/support-access/${grant.id}/deny`)
                              grants.reload()
                            }}
                          >
                            Deny
                          </ActionButton>
                        </div>
                      )}
                      {grant.status === 'approved' && (
                        <ActionButton
                          look="danger"
                          action={async () => {
                            await api('POST', `${path}/support-access/${grant.id}/revoke`)
                            grants.reload()
                          }}
                        >
                          End access now
                        </ActionButton>
                      )}
                    </td>
                  </tr>
                ))}
              </Table>
            )
          }
        </Loaded>
      </Card>
    </>
  )
}

/** For our support staff: ask a college for access. */
export function SupportRequests() {
  const me = useMe()
  const load = useCallback(() => api<Schemas['MySupportGrant'][]>('GET', '/support/requests'), [])
  const requests = useLoad(load)
  const [sent, setSent] = useState(false)
  if (!me.is_support) return <Notice kind="error">This page is for support staff.</Notice>
  return (
    <>
      <PageTitle title="Support requests" />
      <Section title="Ask for access">
        <div className="max-w-md space-y-4">
          {sent && <Notice kind="success">Sent. An administrator of the college must approve it.</Notice>}
          <Form
            submit="Send request"
            onSubmit={async (values) => {
              setSent(false)
              await api('POST', '/support/requests', { ...values, minutes: Number(values.minutes) })
              setSent(true)
              requests.reload()
            }}
          >
            <Field
              label="Organization ID"
              hint="The college finds this under Settings."
              name="organization_slug"
              required
            />
            <Field
              label="Reason"
              name="reason"
              hint="The college will read this."
              required
              minLength={10}
              maxLength={500}
            />
            <Select label="Time needed" name="minutes" defaultValue={60}>
              {durations.map((minutes) => (
                <option key={minutes} value={minutes}>
                  {formatMinutes(minutes)}
                </option>
              ))}
            </Select>
          </Form>
        </div>
      </Section>
      <Section title="Your requests">
        <Loaded {...requests}>
          {(items) =>
            items.length === 0 ? (
              <Empty>You have not asked for access yet.</Empty>
            ) : (
              <Table head={['Organization', 'Reason', 'Status']}>
                {items.map((grant) => (
                  <tr key={grant.id}>
                    <td>{grant.organization_slug}</td>
                    <td>{grant.reason}</td>
                    <td>
                      {statusNames[grant.status]}
                      {grant.status === 'approved' && grant.expires_at && `, until ${formatTime(grant.expires_at)}`}
                    </td>
                  </tr>
                ))}
              </Table>
            )
          }
        </Loaded>
      </Section>
    </>
  )
}
