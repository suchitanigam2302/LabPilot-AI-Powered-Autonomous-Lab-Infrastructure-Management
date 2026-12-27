import { useCallback, useState } from 'react'
import { Link, useSearchParams } from 'react-router'
import { api, listAll, type Schemas } from '../api/client'
import { HealthBadge, healthLabels, type Health } from '../components/Health'
import { Meter } from '../components/Usage'
import {
  ActionButton,
  Card,
  CopyBox,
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
import { formatAgo, formatTime } from '../lib/format'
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
              {created.reinstall && ' Reinstalled computers of this lab get their old record back.'}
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
                reinstall: values.reinstall === 'on',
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
          <Field
            label="Number of computers"
            name="max_uses"
            type="number"
            min={1}
            max={500}
            defaultValue={1}
            required
          />
          <Select label="Valid for" name="valid_hours" defaultValue="24">
            <option value="1">1 hour</option>
            <option value="24">1 day</option>
            <option value="168">7 days</option>
          </Select>
          <label className="flex gap-3">
            <input type="checkbox" name="reinstall" className="mt-1 size-4" />
            <span>
              <span className="text-sm font-medium">Also accept reinstalled computers</span>
              <span className="block text-sm text-slate-600">
                For computers of this lab that were set up again from an image. They keep their name and history. Keep
                this token safe: it can take over the record of a computer that is switched off.
              </span>
            </span>
          </label>
        </Form>
      </div>
      <Loaded {...tokens}>
        {(items) =>
          items.length > 0 && (
            <div className="mt-6">
              <Table head={['Unused tokens for this lab', 'Used', 'Expires', '']}>
                {items.map((token) => (
                  <tr key={token.id}>
                    <td>
                      Created {formatTime(token.created_at)}
                      {token.reinstall && <span className="block text-slate-600">Also for reinstalled computers</span>}
                    </td>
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

export function ComputerTable({ computers }: { computers: Computer[] }) {
  const { path } = useOrganization()
  const sorted = computers.toSorted(
    (a, b) => order.indexOf(a.health) - order.indexOf(b.health) || a.name.localeCompare(b.name),
  )
  return (
    <Table head={['Computer', 'Health', 'Processor', 'Memory', 'Fullest drive', 'Last seen']}>
      {sorted.map((computer) => (
        <tr key={computer.id}>
          <td>
            <Link className="font-medium text-sky-900 underline" to={`${path}/computers/${computer.id}`}>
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
  // Kept in the address, so a filtered list can be opened from the dashboard.
  const [params, setParams] = useSearchParams()
  const lab = params.get('lab') ?? ''
  const health = params.get('health') ?? ''
  const [search, setSearch] = useState('')
  const choose = (name: string, value: string) => {
    setParams(
      (old) => {
        if (value) old.set(name, value)
        else old.delete(name)
        return old
      },
      { replace: true },
    )
  }

  return (
    <>
      <PageTitle title="Computers" about="Readings refresh by themselves every 30 seconds." />
      <Loaded {...fleet}>
        {({ computers, labs }) => {
          const shown = computers
            .filter((c) => !lab || c.lab_id === lab)
            .filter((c) => !health || c.health === health)
            .filter((c) => `${c.name} ${c.hostname}`.toLowerCase().includes(search.trim().toLowerCase()))
          const manageable = labs.filter((l) => l.can_update)
          return (
            <>
              <Card>
                {computers.length === 0 ? (
                  <Empty>
                    {labs.length === 0
                      ? 'Add a lab first. Then you can add its computers here.'
                      : 'No computers yet. Create an enrollment token, then install the agent on each computer.'}
                  </Empty>
                ) : (
                  <>
                    <div className="mb-6 grid max-w-3xl gap-4 sm:grid-cols-3">
                      <Select label="Lab" value={lab} onChange={(event) => choose('lab', event.target.value)}>
                        <option value="">All labs</option>
                        {labs.map((l) => (
                          <option key={l.id} value={l.id}>
                            {l.name}
                          </option>
                        ))}
                      </Select>
                      <Select label="Health" value={health} onChange={(event) => choose('health', event.target.value)}>
                        <option value="">Any</option>
                        {order.map((state) => (
                          <option key={state} value={state}>
                            {healthLabels[state].name}
                          </option>
                        ))}
                      </Select>
                      <Field
                        label="Search"
                        type="search"
                        value={search}
                        onChange={(event) => setSearch(event.target.value)}
                      />
                    </div>
                    <p className="mb-3 text-sm text-slate-600">
                      {shown.length} of {computers.length} computers
                    </p>
                    {shown.length > 0 ? (
                      <ComputerTable computers={shown} />
                    ) : (
                      <Empty>No computers match these filters.</Empty>
                    )}
                  </>
                )}
              </Card>
              {manageable.length > 0 && <Enrollment labs={manageable} />}
            </>
          )
        }}
      </Loaded>
    </>
  )
}
