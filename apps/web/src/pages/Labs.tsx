import { useCallback, useState } from 'react'
import { Link } from 'react-router'
import { api, listAll, type Schemas } from '../api/client'
import {
  ActionButton,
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
import { useLoad } from '../lib/useLoad'
import { useOrganization } from './Organization'

type Lab = Schemas['Lab']
const localZone = Intl.DateTimeFormat().resolvedOptions().timeZone
const zones = [...new Set(['UTC', localZone, ...Intl.supportedValuesOf('timeZone')])]

const days = [
  ['mon', 'Monday'],
  ['tue', 'Tuesday'],
  ['wed', 'Wednesday'],
  ['thu', 'Thursday'],
  ['fri', 'Friday'],
  ['sat', 'Saturday'],
  ['sun', 'Sunday'],
] as const

type Hours = NonNullable<Lab['operating_hours']>
const usual = { opens: '09:00', closes: '17:00' }
const workdays: Hours = { mon: usual, tue: usual, wed: usual, thu: usual, fri: usual }

/** Null means unknown, and no day at all means always open. */
function readHours(values: Record<string, string>): Lab['operating_hours'] {
  if (values.hours === 'unknown') return null
  const hours: Hours = {}
  if (values.hours === 'always') return hours
  for (const [day, name] of days) {
    const opens = values[`${day}_opens`]
    const closes = values[`${day}_closes`]
    if (!opens !== !closes) throw new Error(`${name}: enter both an opening and a closing time.`)
    if (opens && closes) hours[day] = { opens, closes }
  }
  if (Object.keys(hours).length === 0) throw new Error('Enter the hours of at least one day.')
  return hours
}

export function describeHours(lab: Lab): string {
  const hours = lab.operating_hours
  if (!hours) return 'Not set, so offline alerts are off'
  const open = days.flatMap(([day, name]) => {
    const period = hours[day]
    return period ? [`${name.slice(0, 3)} ${period.opens}–${period.closes}`] : []
  })
  return open.length ? open.join(', ') : 'Always open'
}

function LabFields({ lab }: { lab?: Lab }) {
  const known = lab?.operating_hours
  const [hours, setHours] = useState(!lab ? '' : !known ? 'unknown' : Object.keys(known).length ? 'days' : 'always')
  const shown = known && Object.keys(known).length ? known : workdays
  return (
    <>
      <Field label="Name" name="name" required maxLength={100} defaultValue={lab?.name} />
      <Field label="Location" name="location" maxLength={200} defaultValue={lab?.location} />
      <Select label="Time zone" name="timezone" defaultValue={lab?.timezone ?? localZone}>
        {zones.map((zone) => (
          <option key={zone}>{zone}</option>
        ))}
      </Select>
      <Select
        label="When is the lab open?"
        name="hours"
        required
        value={hours}
        onChange={(event) => setHours(event.target.value)}
      >
        <option value="" disabled>
          Choose…
        </option>
        <option value="days">At certain hours</option>
        <option value="always">Always</option>
        {/* The API cannot forget hours that were set. */}
        {!known && <option value="unknown">I don’t know yet</option>}
      </Select>
      {hours === 'always' && (
        <p className="text-sm text-slate-600">
          A computer that loses contact opens an alert at any time, also at night.
        </p>
      )}
      {hours === 'unknown' && (
        <p className="text-sm text-slate-600">
          Nobody is told when a computer goes offline until you set the opening hours.
        </p>
      )}
      {hours === 'days' && <Schedule hours={shown} />}
    </>
  )
}

function Schedule({ hours }: { hours: Hours }) {
  return (
    <fieldset className="min-w-0">
      <legend className="text-sm font-medium">Opening hours</legend>
      <p className="mb-2 text-sm text-slate-600">
        Leave a day empty if the lab is closed. Computers that are off outside these hours open no alerts.
      </p>
      <div
        aria-hidden="true"
        className="grid grid-cols-[5rem_1fr_1fr] gap-2 sm:grid-cols-[6rem_1fr_1fr] sm:gap-3 text-sm text-slate-600"
      >
        <span className="col-start-2">Opens</span>
        <span>Closes</span>
      </div>
      {days.map(([day, name]) => (
        <div
          key={day}
          className="grid grid-cols-[5rem_1fr_1fr] items-center gap-2 py-1 text-sm sm:grid-cols-[6rem_1fr_1fr] sm:gap-3"
        >
          <span>{name}</span>
          {(['opens', 'closes'] as const).map((edge) => (
            <input
              key={edge}
              type="time"
              name={`${day}_${edge}`}
              aria-label={`${name} ${edge}`}
              defaultValue={hours[day]?.[edge]}
              className="w-full min-w-0 rounded-md border border-slate-400 px-2 py-1"
            />
          ))}
        </div>
      ))}
    </fieldset>
  )
}

const readLab = (values: Record<string, string>) => ({
  name: values.name,
  location: values.location,
  timezone: values.timezone,
  operating_hours: readHours(values),
})

export function Labs() {
  const { path, isAdmin } = useOrganization()
  const load = useCallback(() => listAll<Lab>(`${path}/labs`), [path])
  const labs = useLoad(load)
  const [editing, setEditing] = useState<string>()
  const [added, setAdded] = useState(0)
  return (
    <>
      <PageTitle title="Labs" />
      <Card>
        <Loaded {...labs}>
          {(items) =>
            items.length === 0 ? (
              <Empty>{isAdmin ? 'No labs yet. Add the first one below.' : 'No labs yet.'}</Empty>
            ) : (
              <Table head={['Lab', 'Location', 'Opening hours', '']}>
                {items.map((lab) =>
                  editing === lab.id ? (
                    <tr key={lab.id}>
                      <td colSpan={4}>
                        <Form
                          className="max-w-sm space-y-4"
                          submit="Save"
                          onSubmit={async (values) => {
                            await api('PATCH', `${path}/labs/${lab.id}`, readLab(values))
                            setEditing(undefined)
                            labs.reload()
                          }}
                        >
                          <LabFields lab={lab} />
                        </Form>
                        <Button look="secondary" className="mt-3" onClick={() => setEditing(undefined)}>
                          Cancel
                        </Button>
                      </td>
                    </tr>
                  ) : (
                    <tr key={lab.id}>
                      <td>
                        <Link className="font-medium text-sky-900 underline" to={lab.id}>
                          {lab.name}
                        </Link>
                      </td>
                      <td>{lab.location || 'Not set'}</td>
                      <td>
                        {describeHours(lab)}
                        <span className="block text-slate-600">{lab.timezone}</span>
                      </td>
                      <td>
                        <div className="flex flex-wrap gap-2">
                          {lab.can_update && (
                            <Button look="secondary" aria-label={`Edit ${lab.name}`} onClick={() => setEditing(lab.id)}>
                              Edit
                            </Button>
                          )}
                          {isAdmin && (
                            <ActionButton
                              look="danger"
                              confirm={`Archive ${lab.name}? People with roles only for this lab lose access to it.`}
                              action={async () => {
                                await api('DELETE', `${path}/labs/${lab.id}`)
                                labs.reload()
                              }}
                            >
                              Archive
                            </ActionButton>
                          )}
                        </div>
                      </td>
                    </tr>
                  ),
                )}
              </Table>
            )
          }
        </Loaded>
      </Card>
      {isAdmin && (
        <Section title="Add a lab">
          <Form
            className="max-w-sm space-y-4"
            submit="Add lab"
            onSubmit={async (values) => {
              await api('POST', `${path}/labs`, readLab(values))
              setAdded((count) => count + 1)
              labs.reload()
            }}
          >
            <LabFields key={added} />
          </Form>
        </Section>
      )}
    </>
  )
}
