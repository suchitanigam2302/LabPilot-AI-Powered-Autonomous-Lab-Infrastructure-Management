import { useCallback, useState, type ComponentProps } from 'react'
import { Link } from 'react-router'
import { api, listAll, type Schemas } from '../api/client'
import { Card, Field, Form, Loaded, Notice, PageTitle } from '../components/ui'
import { useMe } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { useOrganization } from './Organization'

type Settings = Schemas['AlertEmailSettings']

function Check({ label, hint, ...input }: { label: string; hint?: string } & ComponentProps<'input'>) {
  return (
    <label className="flex items-start gap-3 text-sm">
      <input type="checkbox" className="mt-0.5 size-4 accent-sky-800" {...input} />
      <span>
        <span className="font-medium">{label}</span>
        {hint && <span className="block text-slate-600">{hint}</span>}
      </span>
    </label>
  )
}

function Choices({
  settings,
  labs,
  saved,
}: {
  settings: Settings
  labs: Schemas['Lab'][]
  saved: (settings: Settings) => void
}) {
  const { path } = useOrganization()
  const [allLabs, setAllLabs] = useState(settings.lab_ids === null)
  const [chosen, setChosen] = useState(() => new Set(settings.lab_ids ?? []))
  const [critical, setCritical] = useState(settings.critical)
  const [summary, setSummary] = useState(settings.summary)
  const [quiet, setQuiet] = useState(settings.quiet_from !== null)
  const [from, setFrom] = useState(settings.quiet_from ?? '20:00')
  const [to, setTo] = useState(settings.quiet_to ?? '07:00')
  const [timezone, setTimezone] = useState(settings.timezone)
  return (
    <Form
      submit="Save"
      className="max-w-xl space-y-6"
      onSubmit={async () => {
        if (!allLabs && chosen.size === 0) throw new Error('Choose at least one lab, or turn the emails off.')
        const result = await api<Settings>('PUT', `${path}/alert-email`, {
          critical,
          summary,
          lab_ids: allLabs ? null : [...chosen],
          quiet_from: quiet ? from : null,
          quiet_to: quiet ? to : null,
          timezone,
        })
        saved(result)
      }}
    >
      <fieldset className="space-y-3">
        <legend className="mb-2 font-semibold">What to send</legend>
        <Check
          label="Critical alerts, at once"
          hint="At most one email every 15 minutes, with everything new in it."
          checked={critical}
          onChange={(event) => setCritical(event.target.checked)}
        />
        <Check
          label="A summary in the morning"
          hint="Every alert that is still active, from 07:00. No email if there is nothing to tell."
          checked={summary}
          onChange={(event) => setSummary(event.target.checked)}
        />
      </fieldset>
      <fieldset className="space-y-3">
        <legend className="mb-2 font-semibold">Labs</legend>
        <Check
          label="All my labs, also new ones"
          checked={allLabs}
          onChange={(event) => setAllLabs(event.target.checked)}
        />
        {!allLabs &&
          labs.map((lab) => (
            <Check
              key={lab.id}
              label={lab.name}
              checked={chosen.has(lab.id)}
              onChange={(event) => {
                const next = new Set(chosen)
                if (event.target.checked) next.add(lab.id)
                else next.delete(lab.id)
                setChosen(next)
              }}
            />
          ))}
      </fieldset>
      <fieldset className="space-y-3">
        <legend className="mb-2 font-semibold">Quiet hours</legend>
        <Check
          label="Send nothing during these hours"
          hint="Afterwards, you get the critical alerts that are still open."
          checked={quiet}
          onChange={(event) => setQuiet(event.target.checked)}
        />
        {quiet && (
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="From" type="time" required value={from} onChange={(event) => setFrom(event.target.value)} />
            <Field label="Until" type="time" required value={to} onChange={(event) => setTo(event.target.value)} />
          </div>
        )}
      </fieldset>
      <Field
        label="Time zone"
        hint="For the summary and the quiet hours."
        list="timezones"
        required
        value={timezone}
        onChange={(event) => setTimezone(event.target.value)}
      />
      <datalist id="timezones">
        {Intl.supportedValuesOf('timeZone').map((name) => (
          <option key={name} value={name} />
        ))}
      </datalist>
    </Form>
  )
}

export function AlertEmail() {
  const me = useMe()
  const { path } = useOrganization()
  const [saved, setSaved] = useState<{ settings: Settings; times: number }>()
  const load = useCallback(
    () => Promise.all([api<Settings>('GET', `${path}/alert-email`), listAll<Schemas['Lab']>(`${path}/labs`)]),
    [path],
  )
  const page = useLoad(load)
  return (
    <>
      <PageTitle title="My alert emails" about={`They go to ${me.email}. Only you can see and change this.`} />
      <Card>
        <Loaded {...page}>
          {([settings, labs]) => (
            <div className="space-y-6">
              {!me.email_available && <Notice kind="info">This server does not send email yet.</Notice>}
              {me.email_available && !settings.can_receive && (
                <Notice kind="info">
                  You get no emails until you confirm your address{' '}
                  <Link className="underline" to="/account">
                    in your account
                  </Link>
                  .
                </Notice>
              )}
              {saved && <Notice kind="success">Saved.</Notice>}
              <Choices
                key={saved?.times ?? 0}
                settings={saved?.settings ?? settings}
                labs={labs}
                saved={(result) => setSaved((old) => ({ settings: result, times: (old?.times ?? 0) + 1 }))}
              />
            </div>
          )}
        </Loaded>
      </Card>
    </>
  )
}
