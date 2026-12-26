import { useCallback, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router'
import { ApiError, api, listAll, type Schemas } from '../api/client'
import { Badge, type Tone } from '../components/Badge'
import {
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
  TextArea,
} from '../components/ui'
import { formatAgo, formatDuration, formatTime } from '../lib/format'
import { useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { usePages } from '../lib/usePages'
import { usePolling } from '../lib/usePolling'
import { RequestTable } from './Maintenance'
import { Reason } from './Monitoring'
import { useOrganization } from './Organization'

type Diagnosis = Schemas['Diagnosis']
type Detail = Schemas['DiagnosisDetail']
type AiState = Schemas['AiSettingsState']
type Symptom = Diagnosis['symptom']

const symptoms: Record<Symptom, string> = {
  slow: 'It is slow',
  freezing: 'It freezes or stops responding',
  unexpected_restarts: 'It restarts by itself',
  overheating: 'It is hot or loud',
  disk_space: 'It runs out of space',
  network: 'The network or internet does not work',
  printing: 'Printing does not work',
  clock: 'The clock is wrong',
  other: 'Something else',
}
const statuses: Record<Diagnosis['status'], [name: string, tone: Tone]> = {
  queued: ['Waiting to start', 'neutral'],
  running: ['Working', 'info'],
  completed: ['Done', 'good'],
  failed: ['Not finished', 'critical'],
}
const failures: Record<string, string> = {
  ai_disabled: 'An administrator turned AI diagnosis off.',
  monitoring_disabled: 'Monitoring was turned off.',
  computer_retired: 'The computer was retired.',
  ai_not_configured: 'This platform has no AI provider set up.',
  mcp_unavailable: 'The AI could not read the computer’s data, because the MCP server did not answer.',
  provider_unavailable: 'The AI provider did not answer. Try again later.',
  provider_refused: 'The AI provider refused the request. Tell whoever runs this platform.',
  provider_unexpected_reply: 'The AI provider sent an answer that could not be used. Try again.',
  egress_blocked: 'The privacy check found something that must not leave the platform, so nothing more was sent.',
  invalid_report: 'The AI’s report did not match the evidence, so it is not shown.',
  timed_out: 'The diagnosis took too long and was stopped.',
  interrupted: 'The diagnosis was interrupted. It is never repeated by itself.',
  waited_too_long: 'The diagnosis waited too long to start. Try again.',
  internal_error: 'Something went wrong on the platform. Try again.',
  invalid_token: 'You lost access to this computer while the diagnosis was running.',
  mfa_setup_required: 'Your role needs two-step verification before you can use AI diagnosis.',
}
const tools: Record<string, string> = {
  get_diagnostic_report: 'Report from fixed rules',
  get_computer: 'Condition of the computer',
  get_metrics: 'Readings over time',
  get_system_processes: 'System processes',
  compare_with_lab: 'Comparison with the lab',
  list_alerts: 'Alerts',
  list_action_history: 'Earlier maintenance',
  list_available_actions: 'Maintenance actions that are allowed',
  propose_maintenance_action: 'Suggestion of a maintenance action',
  unknown_tool: 'Something it is not allowed to do',
}
const outcomes = { ok: 'Done', error: 'No result', blocked: 'Refused' }
const confidence = { low: 'Low', medium: 'Medium', high: 'High' }

function DiagnosisStatus({ status }: { status: Diagnosis['status'] }) {
  return <Badge tone={statuses[status][1]}>{statuses[status][0]}</Badge>
}

const modelName = (state: { provider: string | null; model: string | null }) =>
  state.provider === 'fake' ? 'Test model without AI' : (state.model ?? 'Not chosen yet')

/** Says honestly what answers here, or why nothing can. */
function Availability({ state }: { state: AiState }) {
  const { isAdmin, path } = useOrganization()
  if (state.provider === 'none') {
    return (
      <Notice kind="info">
        This platform has no AI provider set up yet, so no diagnosis can start. Whoever runs the platform must add one.
        The{' '}
        <Link className="underline" to={`${path}/computers`}>
          diagnostic report
        </Link>{' '}
        of each computer works without AI.
      </Notice>
    )
  }
  if (!state.enabled) {
    return (
      <Notice kind="info">
        AI diagnosis is off for this organization.{' '}
        {isAdmin ? (
          <Link className="underline" to="settings">
            Read what is shared, and turn it on
          </Link>
        ) : (
          'An administrator can turn it on.'
        )}
      </Notice>
    )
  }
  return state.provider === 'fake' ? (
    <Notice kind="info">
      This platform uses a test model. It follows fixed rules and is not an AI. Nothing is sent to an AI provider.
    </Notice>
  ) : null
}

type Draft = { computer_id: string; symptom: Symptom; alert_id?: string; description?: string }

function Start({ computers }: { computers: Schemas['Computer'][] }) {
  const { path } = useOrganization()
  const navigate = useNavigate()
  const [search] = useSearchParams()
  const wanted = search.get('computer')
  const alert = search.get('alert')
  const first = computers.find((c) => c.id === wanted) ?? computers[0]
  const [computer, setComputer] = useState(first?.id ?? '')
  const [symptom, setSymptom] = useState<Symptom>('slow')
  const [description, setDescription] = useState('')
  const [preview, setPreview] = useState<string>()

  async function start(sent?: string) {
    const body: Draft = { computer_id: computer, symptom }
    if (alert && computer === wanted) body.alert_id = alert
    if (sent) body.description = sent
    try {
      const created = await api<Diagnosis>('POST', `${path}/diagnoses`, body)
      await navigate(`${path}/assistant/${created.id}`)
    } catch (error) {
      // Names in the organization changed since the preview, so show it again.
      if (error instanceof ApiError && error.code === 'description_changed') setPreview(undefined)
      throw error
    }
  }

  if (preview !== undefined) {
    return (
      <div className="max-w-xl space-y-4">
        <h3 className="font-medium">
          {preview ? 'This is the text that the AI will read' : 'Nothing of your description can be sent'}
        </h3>
        {preview ? (
          <>
            <p data-testid="preview" className="rounded-md border border-slate-300 bg-slate-50 px-4 py-3 break-words">
              {preview}
            </p>
            <p className="text-sm text-slate-600">
              Names, addresses, numbers and words that could identify someone were removed. Read it again: do not
              continue if it still says something about a person.
            </p>
          </>
        ) : (
          <p className="text-sm text-slate-700">
            Every part could identify a person or a computer. You can start with the symptom alone.
          </p>
        )}
        <Form
          submit={preview ? 'Send this and start' : 'Start without a description'}
          onSubmit={() => start(preview)}
        />
        <Button look="secondary" onClick={() => setPreview(undefined)}>
          Change the description
        </Button>
      </div>
    )
  }
  return (
    <Form
      className="max-w-xl space-y-4"
      submit="Continue"
      onSubmit={async () => {
        const typed = description.trim()
        if (!typed) return start()
        const checked = await api<Schemas['DescriptionPreview']>('POST', `${path}/diagnoses/description-preview`, {
          description: typed,
        })
        setPreview(checked.description)
      }}
    >
      <Select label="Computer" value={computer} onChange={(event) => setComputer(event.target.value)}>
        {computers.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name}, {c.lab_name}
          </option>
        ))}
      </Select>
      <Select label="What is wrong?" value={symptom} onChange={(event) => setSymptom(event.target.value as Symptom)}>
        {Object.entries(symptoms).map(([value, name]) => (
          <option key={value} value={value}>
            {name}
          </option>
        ))}
      </Select>
      <TextArea
        label="Description (optional)"
        maxLength={300}
        value={description}
        onChange={(event) => setDescription(event.target.value)}
        hint="Write in English. Do not write about people. You see exactly what is sent before anything starts."
      />
    </Form>
  )
}

function DiagnosisTable({ items }: { items: Diagnosis[] }) {
  const { path } = useOrganization()
  return (
    <Table head={['Problem', 'Computer', 'Status', 'Asked by']}>
      {items.map((diagnosis) => (
        <tr key={diagnosis.id}>
          <td className="max-w-md">
            <Link className="font-medium text-sky-900 underline" to={`${path}/assistant/${diagnosis.id}`}>
              {symptoms[diagnosis.symptom]}
            </Link>
            {diagnosis.summary && <span className="block text-slate-600">{diagnosis.summary}</span>}
          </td>
          <td>
            {diagnosis.computer_name}
            <span className="block text-slate-600">{diagnosis.lab_name}</span>
          </td>
          <td>
            <DiagnosisStatus status={diagnosis.status} />
          </td>
          <td>
            {diagnosis.requested_by_name}
            <span className="block text-slate-600">{formatAgo(diagnosis.created_at)}</span>
          </td>
        </tr>
      ))}
    </Table>
  )
}

/** Earlier diagnoses, of every computer or of one. */
export function Diagnoses({ computerId }: { computerId?: string }) {
  const { path } = useOrganization()
  const list = usePages<Diagnosis>(`${path}/diagnoses?limit=${computerId ? `5&computer_id=${computerId}` : '20'}`)
  usePolling(list.reload)
  return (
    <Loaded {...list}>
      {({ items, more }) =>
        items.length === 0 ? (
          <Empty>No diagnoses yet.</Empty>
        ) : (
          <>
            <DiagnosisTable items={items} />
            {more && (
              <Button look="secondary" className="mt-4" onClick={list.showOlder}>
                Show older diagnoses
              </Button>
            )}
          </>
        )
      }
    </Loaded>
  )
}

export function Assistant() {
  const { path, isAdmin, isStaff } = useOrganization()
  const load = useCallback(
    () =>
      Promise.all([
        api<AiState>('GET', `${path}/ai-settings`),
        isStaff ? listAll<Schemas['Computer']>(`${path}/computers`) : [],
      ]),
    [path, isStaff],
  )
  const data = useLoad(load)
  return (
    <>
      <PageTitle
        title="AI assistant"
        about="It reads the condition of one computer through the MCP server, explains what may be wrong, and can suggest maintenance. It cannot run anything."
      >
        {isAdmin && (
          <ActionLink look="secondary" to="settings">
            AI settings
          </ActionLink>
        )}
      </PageTitle>
      <Loaded {...data}>
        {([state, all]) => {
          const computers = all.filter((c) => c.can_request_actions)
          const ready = state.enabled && state.provider !== 'none'
          return (
            <>
              <Availability state={state} />
              {ready && isStaff && (
                <Section
                  title="Diagnose a computer"
                  action={
                    <span className="text-sm text-slate-600">
                      {state.used_today} of {state.daily_limit} used in the last 24 hours
                    </span>
                  }
                >
                  {computers.length ? (
                    <Start computers={computers} />
                  ) : (
                    <Empty>There is no computer that you may diagnose. Add one first.</Empty>
                  )}
                </Section>
              )}
            </>
          )
        }}
      </Loaded>
      <Section title="Diagnoses">
        <Diagnoses />
      </Section>
    </>
  )
}

function Steps({ steps }: { steps: Detail['steps'] }) {
  return (
    <ol className="divide-y divide-slate-200 text-sm">
      {steps.map((step) => (
        <li key={step.seq} id={step.evidence_id} className="py-3">
          <details>
            <summary className="cursor-pointer">
              <span className="mr-3 font-mono text-slate-600">{step.evidence_id}</span>
              <span className="font-medium">{tools[step.tool_name] ?? step.tool_name}</span>
              <span className="ml-3 text-slate-600">{outcomes[step.outcome]}</span>
            </summary>
            <pre className="mt-3 max-h-80 overflow-auto rounded-md bg-slate-50 p-3 text-xs">
              {JSON.stringify(step.result ?? 'Deleted after 90 days.', null, 2)}
            </pre>
          </details>
        </li>
      ))}
    </ol>
  )
}

function EvidenceLinks({ ids }: { ids: string[] }) {
  return ids.map((id) => (
    <a key={id} className="mr-2 font-mono text-sm text-sky-800 underline" href={`#${id}`}>
      {id}
    </a>
  ))
}

function List({ items }: { items: string[] }) {
  return (
    <ul className="max-w-prose list-disc space-y-1 pl-5">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  )
}

function Report({ report }: { report: NonNullable<Detail['report']> }) {
  return (
    <>
      <Section title="What the assistant thinks">
        <p className="max-w-prose text-lg">{report.summary}</p>
        <p className="mt-2 text-sm text-slate-600">This can be wrong. Check the evidence before you act on it.</p>
      </Section>
      <Section title="Probable causes">
        {report.probable_causes.length ? (
          <ul className="space-y-5">
            {report.probable_causes.map((cause) => (
              <li key={cause.cause} className="max-w-prose">
                <p className="font-medium">{cause.cause}</p>
                <p className="mt-1 text-sm text-slate-600">
                  {confidence[cause.confidence]} confidence, in the model’s own estimate. Evidence:{' '}
                  <EvidenceLinks ids={cause.evidence_ids} />
                </p>
              </li>
            ))}
          </ul>
        ) : (
          <Empty>The evidence does not point to a cause.</Empty>
        )}
      </Section>
      {report.recommendations.length > 0 && (
        <Section title="What you can do">
          <List items={report.recommendations} />
        </Section>
      )}
      {report.evidence.length > 0 && (
        <Section title="Evidence">
          <ul className="space-y-2">
            {report.evidence.map((item) => (
              <li key={item.id + item.finding} className="max-w-prose">
                <EvidenceLinks ids={[item.id]} />
                {item.finding}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {report.limitations.length > 0 && (
        <Section title="What it could not check">
          <List items={report.limitations} />
        </Section>
      )}
    </>
  )
}

function SentData({ id }: { id: string }) {
  const { path } = useOrganization()
  const load = useCallback(() => api<Schemas['SentRecord'][]>('GET', `${path}/diagnoses/${id}/sent-data`), [path, id])
  const records = useLoad(load)
  return (
    <Loaded {...records}>
      {(items) =>
        items.length === 0 ? (
          <Empty>Nothing was sent.</Empty>
        ) : (
          <ol className="divide-y divide-slate-200 text-sm">
            {items.map((record) => (
              <li key={record.seq} className="py-3">
                <details>
                  <summary className="cursor-pointer">
                    <span className="font-medium">Request {record.seq}</span>
                    <span className="ml-3 text-slate-600">
                      {record.outcome === 'sent'
                        ? `To ${modelName({ ...record, model: record.configured_model })}`
                        : 'Blocked, not sent'}
                      , {formatTime(record.created_at)}
                    </span>
                  </summary>
                  <pre className="mt-3 max-h-96 overflow-auto rounded-md bg-slate-50 p-3 text-xs">
                    {record.payload
                      ? JSON.stringify(record.payload, null, 2)
                      : record.outcome === 'blocked'
                        ? `Rule: ${record.blocked_rule}`
                        : 'Deleted after 90 days.'}
                  </pre>
                </details>
              </li>
            ))}
          </ol>
        )
      }
    </Loaded>
  )
}

export function DiagnosisPage() {
  const { path, isAdmin } = useOrganization()
  const { diagnosisId = '' } = useParams()
  const load = useCallback(() => api<Detail>('GET', `${path}/diagnoses/${diagnosisId}`), [path, diagnosisId])
  const detail = useLoad(load)
  const active = detail.data?.status === 'queued' || detail.data?.status === 'running'
  usePolling(detail.reload, active ? 2 : 30)
  const [showSent, setShowSent] = useState(false)
  return (
    <>
      <ActionLink to={`${path}/assistant`}>All diagnoses</ActionLink>
      <Loaded {...detail}>
        {(diagnosis) => (
          <>
            <PageTitle title={`Diagnosis of ${diagnosis.computer_name}`}>
              <DiagnosisStatus status={diagnosis.status} />
            </PageTitle>
            <Card>
              <Facts
                items={[
                  [
                    'Computer',
                    <Link className="underline" to={`${path}/computers/${diagnosis.computer_id}`}>
                      {diagnosis.computer_name}
                    </Link>,
                  ],
                  ['Lab', diagnosis.lab_name],
                  ['Symptom', symptoms[diagnosis.symptom]],
                  ...(diagnosis.description ? [['Description', diagnosis.description] as const] : []),
                  ['Asked by', diagnosis.requested_by_name],
                  ['Asked', formatTime(diagnosis.created_at)],
                  ['Answered by', modelName(diagnosis)],
                  ...(diagnosis.finished_at
                    ? [['Time taken', formatDuration(diagnosis.created_at, diagnosis.finished_at)] as const]
                    : []),
                ]}
              />
            </Card>
            {diagnosis.provider === 'fake' && (
              <div className="mt-6">
                <Notice kind="info">
                  A test model with fixed rules wrote this, not an AI. The readings and suggestions in it are real.
                </Notice>
              </div>
            )}
            {active && (
              <div className="mt-6">
                <Notice kind="info">
                  {diagnosis.status === 'queued'
                    ? 'Waiting to start.'
                    : `Collecting evidence: ${diagnosis.steps.length} checks so far.`}{' '}
                  This usually takes less than two minutes. You can leave this page.
                </Notice>
              </div>
            )}
            {diagnosis.failure_code && (
              <div className="mt-6">
                <Notice kind="error">
                  {failures[diagnosis.failure_code] ?? 'The diagnosis could not be finished.'}{' '}
                  <Link className="underline" to={`${path}/computers/${diagnosis.computer_id}/report`}>
                    Open the report from fixed rules
                  </Link>
                </Notice>
              </div>
            )}
            {diagnosis.report && <Report report={diagnosis.report} />}
            {diagnosis.proposals.length > 0 && (
              <Section title="Suggested maintenance">
                <p className="mb-4 max-w-prose">Nothing runs until a person with the right role approves it.</p>
                <RequestTable requests={diagnosis.proposals} />
              </Section>
            )}
            {diagnosis.steps.length > 0 && (
              <Section title="What it looked at">
                <Steps steps={diagnosis.steps} />
              </Section>
            )}
            {isAdmin && !active && (
              <Section title="What was sent to the model">
                {showSent ? (
                  <SentData id={diagnosis.id} />
                ) : (
                  <Button look="secondary" onClick={() => setShowSent(true)}>
                    Show the exact data
                  </Button>
                )}
              </Section>
            )}
          </>
        )}
      </Loaded>
    </>
  )
}

export function AssistantSettings() {
  const { path } = useOrganization()
  const { confirmed } = useSession()
  const load = useCallback(() => api<AiState>('GET', `${path}/ai-settings`), [path])
  const settings = useLoad(load)
  const change = async (body: object) => {
    await confirmed(() => api('PUT', `${path}/ai-settings`, body))
    settings.reload()
  }
  return (
    <>
      <ActionLink to={`${path}/assistant`}>Back to the AI assistant</ActionLink>
      <PageTitle title="AI settings" />
      <Loaded {...settings}>
        {(state) => (
          <>
            {state.provider === 'none' && <Availability state={state} />}
            <Section title="AI diagnosis">
              <div className="max-w-prose space-y-4">
                <p>
                  AI diagnosis is <strong>{state.enabled ? 'on' : 'off'}</strong>.{' '}
                  {state.enabled
                    ? 'Turning it off stops diagnoses that are running. Nothing more is sent.'
                    : 'A diagnosis starts only when a technician or administrator asks for one.'}
                </p>
                <div className="grid gap-6 text-sm sm:grid-cols-2">
                  <div>
                    <h3 className="font-medium">Sent to the AI provider</h3>
                    <ul className="mt-2 list-disc space-y-1 pl-5">
                      <li>Processor, memory and drive use of one computer</li>
                      <li>Findings, alerts and maintenance, as fixed texts</li>
                      <li>How the computer compares with its lab, as numbers</li>
                      <li>The chosen symptom, and a description after names are removed</li>
                    </ul>
                  </div>
                  <div>
                    <h3 className="font-medium">Never sent</h3>
                    <ul className="mt-2 list-disc space-y-1 pl-5">
                      <li>Names of computers, labs, people or your college</li>
                      <li>Network addresses, sign-ins and passwords</li>
                      <li>Files, browser activity and personal apps</li>
                      <li>Raw monitoring data</li>
                    </ul>
                  </div>
                </div>
                <p className="text-sm text-slate-600">
                  Provider: {state.provider === 'none' ? 'not set up' : modelName(state)}. Administrators can read every
                  request that was sent, on the page of each diagnosis.
                </p>
                <Form
                  key={String(state.enabled)}
                  submit={state.enabled ? 'Turn AI diagnosis off' : 'Turn AI diagnosis on'}
                  onSubmit={({ reason }) => change({ enabled: !state.enabled, reason })}
                >
                  <Reason />
                </Form>
              </div>
            </Section>
            <Section title="Daily limit">
              <Form
                key={state.daily_limit}
                className="max-w-sm space-y-4"
                submit="Save limit"
                onSubmit={({ daily_limit, limit_reason }) =>
                  change({ enabled: state.enabled, daily_limit: Number(daily_limit), reason: limit_reason })
                }
              >
                <Field
                  label="Diagnoses in 24 hours"
                  name="daily_limit"
                  type="number"
                  min={1}
                  max={1000}
                  required
                  defaultValue={state.daily_limit}
                  hint={`${state.used_today} used in the last 24 hours.`}
                />
                <Field
                  label="Reason for the limit"
                  name="limit_reason"
                  required
                  minLength={3}
                  maxLength={500}
                  hint="Kept in the audit log."
                />
              </Form>
            </Section>
          </>
        )}
      </Loaded>
    </>
  )
}
