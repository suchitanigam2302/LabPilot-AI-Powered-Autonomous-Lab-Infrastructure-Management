import { useCallback, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'
import { api, type Page, type Schemas } from '../api/client'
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
import { formatAgo, formatBytes, formatTime, roleNames } from '../lib/format'
import { useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { usePages } from '../lib/usePages'
import { usePolling } from '../lib/usePolling'
import { Reason } from './Monitoring'
import { useOrganization } from './Organization'

type Request = Schemas['ActionRequest']
type Detail = Schemas['ActionRequestDetail']
type Action = Schemas['AvailableAction']

const statuses: Record<Request['status'], [name: string, style: string]> = {
  pending_approval: ['Waiting for approval', 'bg-amber-100 text-amber-950'],
  approved: ['Approved, waiting for the computer', 'bg-sky-100 text-sky-950'],
  dispatched: ['Sent to the computer', 'bg-sky-100 text-sky-950'],
  running: ['Running', 'bg-sky-100 text-sky-950'],
  succeeded: ['Done', 'bg-emerald-100 text-emerald-950'],
  failed: ['Failed', 'bg-red-100 text-red-950'],
  unknown: ['Outcome unknown', 'bg-red-100 text-red-950'],
  rejected: ['Rejected', 'bg-slate-200 text-slate-900'],
  cancelled: ['Cancelled', 'bg-slate-200 text-slate-900'],
  expired: ['Expired', 'bg-slate-200 text-slate-900'],
}
const risks = { low: 'Low', medium: 'Medium', high: 'High' }

// Codes come from fixed lists on the server. Others are shown as they are.
const codes: Record<string, string> = {
  ok: 'The action finished.',
  failed: 'The computer could not finish the action.',
  timed_out: 'The action took too long and was stopped.',
  not_supported: 'This computer does not support the action.',
  service_not_installed: 'The service is not installed on this computer.',
  restart_not_confirmed: 'The computer did not restart in time. Someone may have cancelled it.',
  executor_restarted: 'The maintenance program stopped in the middle. Check the computer.',
  no_reply: 'The computer received the command but never answered. Check it before you try again.',
  no_result: 'The computer started the action but never reported a result. Check it before you try again.',
  expired: 'Nobody decided, or the computer was not available in time.',
  cancelled: 'Someone withdrew the request.',
  maintenance_off: 'Maintenance was turned off.',
  action_off: 'This action was turned off.',
  computer_retired: 'The computer was retired.',
  computer_reinstalled: 'The computer was reinstalled.',
  action_changed: 'The action has changed since the request. Request it again.',
  approval_invalid: 'The approval did not match the request, so nothing was sent.',
  approver_lost_access: 'The approver no longer has the needed role, so nothing was sent.',
  distinct_approver_required: 'Two people are needed for this action, so nothing was sent.',
  action_not_supported: 'The maintenance program on this computer does not offer this action.',
  bad_signature: 'The computer refused the command: its signature is not valid. Tell your administrator.',
  wrong_computer: 'The computer refused the command: it was meant for another one.',
  clock_wrong: 'The computer refused the command: its clock is wrong.',
  unknown_action: 'The computer refused the command: its maintenance program is too old.',
  blocked_by_policy: 'The computer refused the command: its own settings do not allow this action.',
  invalid_params: 'The computer refused the command: a value is not allowed.',
  other: 'The computer gave a reason that this app does not know.',
}
const values: Record<string, string> = {
  print_spooler: 'Print service',
  time_service: 'Time service',
}
const names: Record<string, string> = {
  min_age_days: 'Older than (days)',
  delay_seconds: 'Warning time (seconds)',
  service_key: 'Service',
}
const metrics: Record<string, string> = {
  files_deleted: 'Files deleted',
  files_skipped: 'Files skipped',
  bytes_freed: 'Space freed',
  cpu_cores: 'Processor cores',
  memory_bytes: 'Memory',
}
const events: Record<string, string> = {
  'action.requested': 'Requested',
  'action.approved': 'Approved',
  'action.rejected': 'Rejected',
  'action.cancelled': 'Cancelled',
  'action.expired': 'Expired',
  'action.dispatched': 'Signed and ready to send',
  'action.lapsed': 'Not collected in time, will be signed again',
  'action.delivered': 'Received by the computer',
  'action.accepted': 'Signature checked, started',
  'action.succeeded': 'Finished',
  'action.failed': 'Failed',
  'action.unknown': 'No answer',
}
const text = (value: unknown) => values[String(value)] ?? String(value)

function Status({ status }: { status: Request['status'] }) {
  const [name, style] = statuses[status]
  return <span className={`inline-block rounded px-2 py-0.5 text-sm font-medium ${style}`}>{name}</span>
}

function describe(request: Request): string {
  const chosen = Object.entries(request.params).map(([key, value]) => `${names[key] ?? key}: ${text(value)}`)
  return [request.title, ...chosen].join(', ')
}

const requester = (request: Request) =>
  request.requester_type === 'ai' ? `AI, for ${request.requested_by_name}` : request.requested_by_name

export function RequestTable({ requests }: { requests: Request[] }) {
  const { path } = useOrganization()
  return (
    <Table head={['Action', 'Computer', 'Risk', 'Status', 'Requested']}>
      {requests.map((request) => (
        <tr key={request.id}>
          <td>
            <Link className="font-medium text-sky-900 underline" to={`${path}/maintenance/${request.id}`}>
              {describe(request)}
            </Link>
          </td>
          <td>
            {request.computer_name}
            <span className="block text-slate-600">{request.lab_name}</span>
          </td>
          <td>{risks[request.risk]}</td>
          <td>
            <Status status={request.status} />
          </td>
          <td>
            {requester(request)}
            <span className="block text-slate-600">{formatAgo(request.created_at)}</span>
          </td>
        </tr>
      ))}
    </Table>
  )
}

/** Requests that wait for a decision, with what a person needs to decide. */
function Waiting({ requests }: { requests: Request[] }) {
  const { path } = useOrganization()
  return (
    <ul className="divide-y divide-slate-200">
      {requests.map((request) => (
        <li key={request.id} className="flex flex-wrap items-start justify-between gap-4 py-4 first:pt-0 last:pb-0">
          <div className="min-w-0 max-w-prose">
            <p>
              <Link className="font-medium text-sky-900 underline" to={`${path}/maintenance/${request.id}`}>
                {describe(request)}
              </Link>{' '}
              on {request.computer_name}, {request.lab_name}
            </p>
            <p className="mt-1 text-sm break-words text-slate-700">“{request.reason}”</p>
            <p className="mt-1 text-sm text-slate-600">
              {requester(request)}, {formatAgo(request.created_at)}. Risk: {risks[request.risk].toLowerCase()}. Expires{' '}
              {formatTime(request.expires_at)}.
            </p>
          </div>
          {request.can_approve ? (
            <ActionLink look="primary" to={`${path}/maintenance/${request.id}`}>
              Review
            </ActionLink>
          ) : (
            <span className="text-sm text-slate-600">Someone else must decide</span>
          )}
        </li>
      ))}
    </ul>
  )
}

const history = {
  all: [
    'Everything that was decided',
    '&status=approved&status=dispatched&status=running&status=succeeded&status=failed&status=unknown&status=rejected&status=cancelled&status=expired',
  ],
  active: ['In progress', '&status=approved&status=dispatched&status=running'],
  succeeded: ['Done', '&status=succeeded'],
  problems: ['Failed or unknown', '&status=failed&status=unknown'],
  stopped: ['Rejected, cancelled or expired', '&status=rejected&status=cancelled&status=expired'],
} as const

function History({ query }: { query: string }) {
  const { path } = useOrganization()
  const requests = usePages<Request>(`${path}/action-requests?limit=25${query}`)
  usePolling(requests.reload, 10)
  return (
    <Loaded {...requests}>
      {({ items, more }) =>
        items.length ? (
          <>
            <RequestTable requests={items} />
            {more && (
              <Button look="secondary" className="mt-4" onClick={requests.showOlder}>
                Show older requests
              </Button>
            )}
          </>
        ) : (
          <Empty>Nothing here yet.</Empty>
        )
      }
    </Loaded>
  )
}

export function Maintenance() {
  const { path, isAdmin } = useOrganization()
  const [shown, setShown] = useState<keyof typeof history>('all')
  const waiting = usePages<Request>(`${path}/action-requests?limit=50&status=pending_approval`)
  usePolling(waiting.reload, 10)
  return (
    <>
      <PageTitle title="Maintenance" about="Every action needs a person’s approval. To request one, open a computer.">
        {isAdmin && (
          <ActionLink look="secondary" to="settings">
            Maintenance settings
          </ActionLink>
        )}
      </PageTitle>
      <Section title="Waiting for approval">
        <Loaded {...waiting}>
          {({ items, more }) =>
            items.length ? (
              <>
                {/* What this person can decide comes first. */}
                <Waiting requests={items.toSorted((a, b) => Number(b.can_approve) - Number(a.can_approve))} />
                {more && (
                  <Button look="secondary" className="mt-4" onClick={waiting.showOlder}>
                    Show older requests
                  </Button>
                )}
              </>
            ) : (
              <Empty>No request is waiting.</Empty>
            )
          }
        </Loaded>
      </Section>
      <Section title="Action history">
        <div className="mb-6 max-w-xs">
          <Select label="Show" value={shown} onChange={(e) => setShown(e.target.value as keyof typeof history)}>
            {Object.entries(history).map(([value, [name]]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
          </Select>
        </div>
        <History key={shown} query={history[shown][1]} />
      </Section>
    </>
  )
}

function Decide({ request, reload }: { request: Detail; reload: () => void }) {
  const { path } = useOrganization()
  const { confirmed } = useSession()
  const target = `${path}/action-requests/${request.id}`
  return (
    <>
      {request.approval_blocked_by && (
        <div className="mt-6">
          <Notice kind="info">
            {request.approval_blocked_by === 'own_request'
              ? 'Another organization administrator must approve this, because you requested it.'
              : 'Your role does not allow you to approve an action with this risk.'}
          </Notice>
        </div>
      )}
      {request.can_approve && (
        <Section title="Approve">
          <p className="mb-4 max-w-prose">
            The action above runs on {request.computer_name} as soon as the computer is available, within 4 hours.
          </p>
          <Form
            className="max-w-sm space-y-4"
            submit="Approve this action"
            onSubmit={async ({ comment }) => {
              // The hash ties the approval to exactly what this page showed.
              const body = { request_hash: request.request_hash, comment }
              await confirmed(() => api('POST', `${target}/approve`, body))
              reload()
            }}
          >
            <Field label="Comment (optional)" name="comment" maxLength={500} />
          </Form>
        </Section>
      )}
      {request.can_reject && (
        <Section title="Reject">
          <Form
            className="max-w-sm space-y-4"
            submit="Reject"
            onSubmit={async (values) => {
              await api('POST', `${target}/reject`, values)
              reload()
            }}
          >
            <Field label="Why not?" name="comment" required minLength={3} maxLength={500} />
          </Form>
        </Section>
      )}
      {request.can_cancel && (
        <div className="mt-8">
          <ActionButton
            action={async () => {
              await api('POST', `${target}/cancel`)
              reload()
            }}
          >
            Withdraw request
          </ActionButton>
        </div>
      )}
    </>
  )
}

function eventActor(event: Schemas['ActionEvent']): string {
  if (event.actor_type === 'system') return 'Dispatcher'
  if (event.actor_type === 'agent') return 'Computer'
  const name = event.actor_name ?? 'Former member'
  return event.actor_type === 'ai' ? `AI, for ${name}` : name
}

export function MaintenanceRequest() {
  const { path, overview } = useOrganization()
  const { requestId } = useParams()
  const load = useCallback(() => api<Detail>('GET', `${path}/action-requests/${requestId}`), [path, requestId])
  const detail = useLoad(load)
  usePolling(detail.reload, 5)
  return (
    <>
      <ActionLink to={`${path}/maintenance`}>All requests</ActionLink>
      <Loaded {...detail}>
        {(request) => {
          const result = request.result as { code?: string; metrics?: Record<string, number> } | null
          return (
            <>
              <PageTitle title={request.title} about={request.effect}>
                <Status status={request.status} />
              </PageTitle>
              <Card>
                <Facts
                  items={[
                    [
                      'Computer',
                      <Link className="underline" to={`${path}/computers/${request.computer_id}`}>
                        {request.computer_name}
                      </Link>,
                    ],
                    ['Lab', request.lab_name],
                    ['Risk', risks[request.risk]],
                    ...Object.entries(request.params).map(([key, value]) => [names[key] ?? key, text(value)] as const),
                    ['Requested by', requester(request)],
                    ['Requested', formatTime(request.created_at)],
                    ...(request.status === 'pending_approval' || request.status === 'approved'
                      ? [['Expires', formatTime(request.expires_at)] as const]
                      : []),
                  ]}
                />
                <div className="mt-6 max-w-prose">
                  <h2 className="text-sm text-slate-600">
                    {request.requester_type === 'ai' ? 'Reason, written by an AI. Check it yourself.' : 'Reason'}
                  </h2>
                  <p className="break-words">{request.reason}</p>
                </div>
              </Card>
              {result?.code && (
                <Section title="Result">
                  <p className="max-w-prose">{codes[result.code] ?? result.code}</p>
                  <ul className="mt-2 text-sm">
                    {Object.entries(result.metrics ?? {}).map(([key, value]) => (
                      <li key={key}>
                        {metrics[key] ?? key}:{' '}
                        {key.startsWith('bytes') || key.endsWith('bytes') ? formatBytes(value) : value}
                      </li>
                    ))}
                  </ul>
                </Section>
              )}
              {request.decision && (
                <Section title="Decision">
                  <p>
                    {request.decision.decision === 'approved' ? 'Approved' : 'Rejected'} by {request.decision.by_name} (
                    {roleNames[request.decision.role]}), {formatTime(request.decision.at)}.
                    {request.decision.self_approved && ' This is the person who requested it.'}
                  </p>
                  {request.decision.comment && <p className="mt-1 break-words">“{request.decision.comment}”</p>}
                </Section>
              )}
              <Decide
                request={request}
                reload={() => {
                  detail.reload()
                  overview.reload()
                }}
              />
              <Section title="What happened">
                <Table head={['Time', 'Event', 'Who']}>
                  {request.events.map((event) => (
                    <tr key={event.seq}>
                      <td className="whitespace-nowrap">{formatTime(event.occurred_at)}</td>
                      <td>{events[event.event_type] ?? event.event_type}</td>
                      <td>{eventActor(event)}</td>
                    </tr>
                  ))}
                </Table>
              </Section>
            </>
          )
        }}
      </Loaded>
    </>
  )
}

type Property = { type?: string; enum?: string[]; minimum?: number; maximum?: number; description?: string }

function Parameters({ action }: { action: Action }) {
  const properties = (action.params_schema.properties ?? {}) as Record<string, Property>
  return Object.entries(properties).map(([key, property]) =>
    property.enum ? (
      <Select key={key} label={names[key] ?? key} name={key} required>
        {property.enum.map((value) => (
          <option key={value} value={value}>
            {text(value)}
          </option>
        ))}
      </Select>
    ) : (
      <Field
        key={key}
        label={names[key] ?? key}
        name={key}
        type="number"
        required
        min={property.minimum}
        max={property.maximum}
        hint={`${property.description}. From ${property.minimum} to ${property.maximum}.`}
      />
    ),
  )
}

const blocked = {
  monitoring_disabled: 'Monitoring is off, so no action can be requested.',
  maintenance_disabled: 'Maintenance is off for this organization.',
  executor_not_installed:
    'This computer has the monitoring program only. Actions need the separate maintenance program, which an administrator installs.',
}

export function ComputerMaintenance({ computer }: { computer: Schemas['ComputerDetail'] }) {
  const { path } = useOrganization()
  const navigate = useNavigate()
  const [chosen, setChosen] = useState('')
  const load = useCallback(
    () =>
      Promise.all([
        api<Schemas['ComputerActions']>('GET', `${path}/computers/${computer.id}/available-actions`),
        api<Page<Request>>('GET', `${path}/action-requests?limit=5&computer_id=${computer.id}`),
      ]),
    [path, computer.id],
  )
  const data = useLoad(load)
  return (
    <Section title="Maintenance">
      <Loaded {...data}>
        {([{ blocked_by, actions }, recent]) => {
          const action = actions.find((a) => a.action_key === chosen) ?? actions[0]
          return (
            <div className="space-y-6">
              {recent.items.length > 0 && <RequestTable requests={recent.items} />}
              {blocked_by ? (
                <p className="max-w-prose text-slate-700">{blocked[blocked_by]}</p>
              ) : !action ? (
                <p className="max-w-prose text-slate-700">Your organization allows no action on this computer.</p>
              ) : (
                computer.can_request_actions && (
                  <Form
                    key={action.action_key}
                    className="max-w-md space-y-4"
                    submit="Request this action"
                    onSubmit={async ({ reason, action_key, ...given }) => {
                      const properties = (action.params_schema.properties ?? {}) as Record<string, Property>
                      const params = Object.fromEntries(
                        Object.entries(given).map(([key, value]) => [
                          key,
                          properties[key]?.type === 'integer' ? Number(value) : value,
                        ]),
                      )
                      const created = await api<Detail>('POST', `${path}/computers/${computer.id}/action-requests`, {
                        action_key,
                        params,
                        reason,
                      })
                      await navigate(`${path}/maintenance/${created.id}`)
                    }}
                  >
                    <Select
                      label="Action"
                      name="action_key"
                      value={action.action_key}
                      onChange={(event) => setChosen(event.target.value)}
                    >
                      {actions.map((a) => (
                        <option key={a.action_key} value={a.action_key}>
                          {a.title}
                        </option>
                      ))}
                    </Select>
                    <p className="text-sm text-slate-700">
                      {action.effect} Risk: {risks[action.risk].toLowerCase()}. Needs approval by:{' '}
                      {roleNames[action.approver].toLowerCase()}
                      {action.approver !== 'org_admin' && ' or higher'}.
                    </p>
                    <Parameters action={action} />
                    <Reason />
                  </Form>
                )
              )}
            </div>
          )
        }}
      </Loaded>
    </Section>
  )
}

export function MaintenanceSettings() {
  const { path } = useOrganization()
  const { confirmed } = useSession()
  const load = useCallback(() => api<Schemas['MaintenanceSettings']>('GET', `${path}/maintenance`), [path])
  const settings = useLoad(load)
  const change = async (target: string, body: object) => {
    await confirmed(() => api('PUT', `${path}/${target}`, body))
    settings.reload()
  }
  return (
    <>
      <ActionLink to={`${path}/maintenance`}>All requests</ActionLink>
      <PageTitle title="Maintenance settings" />
      <Loaded {...settings}>
        {({ enabled, require_distinct_approver: distinct, policies }) => (
          <>
            <Section title="Maintenance actions">
              <div className="max-w-prose space-y-4">
                <p>
                  Maintenance is <strong>{enabled ? 'on' : 'off'}</strong>. People can request only the actions listed
                  below, and every request needs an approval. Turning maintenance off cancels everything that a computer
                  has not received yet.
                </p>
                <Form
                  key={String(enabled)}
                  submit={enabled ? 'Turn maintenance off' : 'Turn maintenance on'}
                  onSubmit={({ reason }) => change('maintenance', { enabled: !enabled, reason })}
                >
                  <Reason />
                </Form>
              </div>
            </Section>
            <Section title="Two people for high-risk actions">
              <div className="max-w-prose space-y-4">
                <p>
                  {distinct
                    ? 'On. An administrator cannot approve their own high-risk request.'
                    : 'Off. An administrator can approve their own high-risk request. Each case is marked in the audit log.'}
                </p>
                <Form
                  key={String(distinct)}
                  submit={distinct ? 'Allow one person' : 'Require two people'}
                  onSubmit={({ reason }) =>
                    change('maintenance', { enabled, require_distinct_approver: !distinct, reason })
                  }
                >
                  <Reason />
                </Form>
              </div>
            </Section>
            <Section title="Allowed actions">
              <ul className="max-w-prose space-y-8">
                {policies.map((policy) => (
                  <li key={policy.action_key}>
                    <h3 className="font-medium">
                      {policy.title}: {policy.enabled ? 'allowed' : 'not allowed'}
                    </h3>
                    <p className="mt-1 mb-3 text-sm text-slate-700">
                      {policy.effect} Risk: {risks[policy.risk].toLowerCase()}. Needs approval by:{' '}
                      {roleNames[policy.approver].toLowerCase()}
                      {policy.approver !== 'org_admin' && ' or higher'}.
                    </p>
                    <Form
                      key={String(policy.enabled)}
                      className="flex flex-wrap items-end gap-3"
                      submit={policy.enabled ? 'Stop allowing' : 'Allow'}
                      onSubmit={({ reason }) =>
                        change(`action-policies/${policy.action_key}`, { enabled: !policy.enabled, reason })
                      }
                    >
                      <Field label={`Reason (${policy.title})`} name="reason" required minLength={3} maxLength={500} />
                    </Form>
                  </li>
                ))}
              </ul>
            </Section>
          </>
        )}
      </Loaded>
    </>
  )
}
