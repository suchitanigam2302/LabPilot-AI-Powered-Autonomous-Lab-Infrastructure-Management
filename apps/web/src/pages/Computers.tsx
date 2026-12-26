import { useCallback, useState } from 'react'
import { Link } from 'react-router'
import { api, listAll, type Schemas } from '../api/client'
import { HealthBadge, healthLabels, type Health } from '../components/Health'
import { ActionButton, CopyBox, Field, Form, Loaded, Notice, Section, Select, Table } from '../components/ui'
import { formatAgo, formatPercent, formatTime } from '../lib/format'
import { useLoad } from '../lib/useLoad'
import { usePolling } from '../lib/usePolling'
import { useOrganization } from './Organization'

type Computer = Schemas['Computer']
type Lab = Schemas['Lab']
const order = Object.keys(healthLabels) as Health[]

function Enrollment({ labs }: { labs: Lab[] }) {
  const { path } = useOrganization()
  const [labId, setLabId] = useState(labs[0]?.id ?? '')
  const [created, setCreated] = useState<Schemas['CreatedEnrollmentToken']>()
  const load = useCallback(
    () => api<Schemas['EnrollmentToken'][]>('GET', `${path}/labs/${labId}/enrollment-tokens`),
    [path, labId],
  )
  const tokens = useLoad(load)
  return (
    <Section title="Add computers">
      <div className="max-w-md space-y-4">
        {created && (
          <Notice kind="success">
            <p className="mb-3">
              Use this token when you install the agent. It is not shown again. It works for{' '}
              {created.max_uses === 1 ? '1 computer' : `${created.max_uses} computers`} until{' '}
              {formatTime(created.expires_at)}.
            </p>
            <CopyBox label="Enrollment token" value={created.token} />
          </Notice>
        )}
        <Form
          submit="Create enrollment token"
          onSubmit={async (values) => {
            setCreated(
              await api('POST', `${path}/labs/${labId}/enrollment-tokens`, {
                max_uses: Number(values.max_uses),
                valid_hours: Number(values.valid_hours),
              }),
            )
            tokens.reload()
          }}
        >
          <Select label="Lab" value={labId} onChange={(event) => setLabId(event.target.value)}>
            {labs.map((lab) => (
              <option key={lab.id} value={lab.id}>
                {lab.name}
              </option>
            ))}
          </Select>
          <Field label="Number of computers" name="max_uses" type="number" min={1} max={500} defaultValue={1} required />
          <Select label="Valid for" name="valid_hours" defaultValue="24">
            <option value="1">1 hour</option>
            <option value="24">1 day</option>
            <option value="168">7 days</option>
          </Select>
        </Form>
      </div>
      <Loaded {...tokens}>
        {(items) =>
          items.length > 0 && (
            <div className="mt-6">
              <Table head={['Unused tokens for this lab', 'Used', 'Expires', '']}>
                {items.map((token) => (
                  <tr key={token.id}>
                    <td>Created {formatTime(token.created_at)}</td>
                    <td>
                      {token.used_count} of {token.max_uses}
                    </td>
                    <td>{formatTime(token.expires_at)}</td>
                    <td>
                      <ActionButton
                        action={async () => {
                          await api('DELETE', `${path}/enrollment-tokens/${token.id}`)
                          if (created?.id === token.id) setCreated(undefined)
                          tokens.reload()
                        }}
                      >
                        Revoke
                      </ActionButton>
                    </td>
                  </tr>
                ))}
              </Table>
            </div>
          )
        }
      </Loaded>
    </Section>
  )
}

export function Computers() {
  const { path } = useOrganization()
  const load = useCallback(
    async () => ({
      computers: await listAll<Computer>(`${path}/computers`),
      labs: await listAll<Lab>(`${path}/labs`),
    }),
    [path],
  )
  const fleet = useLoad(load)
  usePolling(fleet.reload)
  const [lab, setLab] = useState('')
  const [health, setHealth] = useState('')
  const [search, setSearch] = useState('')

  return (
    <Loaded {...fleet}>
      {({ computers, labs }) => {
        const inLab = computers.filter((c) => !lab || c.lab_id === lab)
        const shown = inLab
          .filter((c) => !health || c.health === health)
          .filter((c) => `${c.name} ${c.hostname}`.toLowerCase().includes(search.trim().toLowerCase()))
          .sort((a, b) => order.indexOf(a.health) - order.indexOf(b.health) || a.name.localeCompare(b.name))
        const counts = order
          .map((state) => [state, inLab.filter((c) => c.health === state).length] as const)
          .filter(([, count]) => count > 0)
        const manageable = labs.filter((l) => l.can_update)
        return (
          <>
            {computers.length === 0 ? (
              <p>
                {labs.length === 0
                  ? 'Add a lab first. Then you can add its computers here.'
                  : 'No computers yet. Create an enrollment token, then install the agent on each computer.'}
              </p>
            ) : (
              <>
                <div className="grid max-w-2xl gap-4 sm:grid-cols-3">
                  <Select label="Lab" value={lab} onChange={(event) => setLab(event.target.value)}>
                    <option value="">All labs</option>
                    {labs.map((l) => (
                      <option key={l.id} value={l.id}>
                        {l.name}
                      </option>
                    ))}
                  </Select>
                  <Select label="Health" value={health} onChange={(event) => setHealth(event.target.value)}>
                    <option value="">Any</option>
                    {order.map((state) => (
                      <option key={state} value={state}>
                        {healthLabels[state].name}
                      </option>
                    ))}
                  </Select>
                  <Field label="Search" type="search" value={search} onChange={(event) => setSearch(event.target.value)} />
                </div>
                <ul aria-label="Summary" className="my-6 flex flex-wrap gap-6 text-sm">
                  {counts.map(([state, count]) => (
                    <li key={state} className="flex items-center gap-2">
                      <strong className="text-xl">{count}</strong> <HealthBadge health={state} />
                    </li>
                  ))}
                </ul>
                <Table head={['Computer', 'Health', 'Processor', 'Memory', 'Fullest drive', 'Last seen']}>
                  {shown.map((computer) => (
                    <tr key={computer.id}>
                      <td>
                        <Link className="font-medium text-sky-900 underline" to={computer.id}>
                          {computer.name}
                        </Link>
                        <span className="block text-slate-600">{computer.lab_name}</span>
                      </td>
                      <td>
                        <HealthBadge health={computer.health} />
                      </td>
                      <td>{formatPercent(computer.latest?.cpu_percent)}</td>
                      <td>{formatPercent(computer.latest?.memory_percent)}</td>
                      <td>{formatPercent(computer.latest?.disk_max_percent)}</td>
                      <td>{formatAgo(computer.last_seen_at)}</td>
                    </tr>
                  ))}
                </Table>
                {shown.length === 0 && <p className="mt-4 text-sm">No computers match these filters.</p>}
              </>
            )}
            {manageable.length > 0 && <Enrollment labs={manageable} />}
          </>
        )
      }}
    </Loaded>
  )
}
