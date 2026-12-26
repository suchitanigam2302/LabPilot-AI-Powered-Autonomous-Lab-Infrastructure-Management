import { useCallback, useState } from 'react'
import { api, type Schemas } from '../api/client'
import { Field, Form, Loaded, Notice, Section } from '../components/ui'
import { useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { useOrganization } from './Organization'

export function Reason() {
  return <Field label="Reason" name="reason" required minLength={3} maxLength={500} hint="Kept in the audit log." />
}

export function MonitoringSwitch({ enabled, reload }: { enabled: boolean; reload: () => void }) {
  const { path } = useOrganization()
  return (
    <Section title="Computer monitoring">
      <div className="max-w-prose space-y-4">
        <p>
          Monitoring is <strong>{enabled ? 'on' : 'off'}</strong>.{' '}
          {enabled
            ? 'Computers report processor, memory and drive use. They never report who is signed in, open programs, files or websites.'
            : 'No data is accepted from any computer. Data from this pause is never stored, even later.'}
        </p>
        <Form
          key={String(enabled)}
          submit={enabled ? 'Turn monitoring off' : 'Turn monitoring on'}
          onSubmit={async ({ reason }) => {
            await api('PUT', `${path}/monitoring`, { enabled: !enabled, reason })
            reload()
          }}
        >
          <Reason />
        </Form>
      </div>
    </Section>
  )
}

export function ProcessMonitoring() {
  const { path } = useOrganization()
  const { confirmed } = useSession()
  const load = useCallback(() => api<Schemas['ProcessMonitoring']>('GET', `${path}/process-monitoring`), [path])
  const settings = useLoad(load)
  const [saved, setSaved] = useState(false)
  return (
    <Section title="System process monitoring">
      <Loaded {...settings}>
        {({ enabled, process_keys, catalog }) => (
          <div className="max-w-prose space-y-4">
            <p>
              This is <strong>{enabled ? 'on' : 'off'}</strong>. Choose any of these system processes, or none to turn
              it off. No other process can be monitored.
            </p>
            {saved && <Notice kind="success">Saved. Computers follow within a few minutes.</Notice>}
            <Form
              key={`${enabled}${process_keys.join()}`}
              submit="Save selection"
              onSubmit={async ({ reason, ...chosen }) => {
                const keys = catalog.map((entry) => entry.key).filter((key) => key in chosen)
                const body = { enabled: keys.length > 0, process_keys: keys, reason }
                await confirmed(() => api('PUT', `${path}/process-monitoring`, body))
                setSaved(true)
                settings.reload()
              }}
            >
              <fieldset className="space-y-3">
                <legend className="sr-only">System processes</legend>
                {catalog.map((entry) => (
                  <label key={entry.key} className="flex gap-3">
                    <input
                      type="checkbox"
                      name={entry.key}
                      defaultChecked={enabled && process_keys.includes(entry.key)}
                      className="mt-1 size-4"
                    />
                    <span>
                      <span className="font-medium">{entry.title}</span>
                      <span className="block text-sm text-slate-600">
                        {entry.purpose} Reports{' '}
                        {entry.reports_usage
                          ? 'whether it runs, and its processor and memory use.'
                          : 'only whether it runs.'}
                      </span>
                    </span>
                  </label>
                ))}
              </fieldset>
              <Reason />
            </Form>
          </div>
        )}
      </Loaded>
    </Section>
  )
}
