import { QRCodeSVG } from 'qrcode.react'
import { useCallback, useState } from 'react'
import { api, type Schemas } from '../api/client'
import { ActionButton, Button, Field, Form, Loaded, Notice, PageTitle, Section, Table } from '../components/ui'
import { formatTime } from '../lib/format'
import { useMe, useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'

function TwoStep() {
  const me = useMe()
  const { refresh, confirmed } = useSession()
  const [setup, setSetup] = useState<Schemas['MfaSetupResponse']>()
  const [codes, setCodes] = useState<string[]>()

  if (codes) {
    return (
      <div className="max-w-md space-y-4">
        <Notice kind="success">Two-step verification is on.</Notice>
        <p>
          Save these recovery codes somewhere safe. Each works once if you lose your phone. They are not shown again.
        </p>
        <ul
          aria-label="Recovery codes"
          className="grid grid-cols-2 gap-2 rounded-md bg-slate-100 p-4 font-mono text-sm"
        >
          {codes.map((code) => (
            <li key={code}>{code}</li>
          ))}
        </ul>
        <Button onClick={() => setCodes(undefined)}>I saved them</Button>
      </div>
    )
  }
  if (me.mfa_enabled) {
    return (
      <div className="space-y-4">
        <p>On. You enter a code from your authenticator app each time you sign in.</p>
        <div className="flex flex-wrap gap-3">
          <div>
            <ActionButton
              confirm="Your current recovery codes will stop working. Continue?"
              action={async () => {
                const result = await confirmed(() =>
                  api<Schemas['RecoveryCodesResponse']>('POST', '/me/mfa/recovery-codes'),
                )
                setCodes(result.recovery_codes)
              }}
            >
              Replace recovery codes
            </ActionButton>
          </div>
          <div>
            <ActionButton
              look="danger"
              confirm="Turn off two-step verification?"
              action={async () => {
                await confirmed(() => api('POST', '/me/mfa/disable'))
                await refresh()
              }}
            >
              Turn off
            </ActionButton>
          </div>
        </div>
      </div>
    )
  }
  if (!setup) {
    return (
      <div className="space-y-4">
        <p>Off. Organization administrators must turn it on.</p>
        <ActionButton
          look="primary"
          action={async () =>
            setSetup(await confirmed(() => api<Schemas['MfaSetupResponse']>('POST', '/me/mfa/setup')))
          }
        >
          Set up
        </ActionButton>
      </div>
    )
  }
  return (
    <div className="max-w-md space-y-4">
      <p>Scan this with an authenticator app, then enter the code it shows.</p>
      <QRCodeSVG value={setup.otpauth_uri} size={192} marginSize={4} title="Setup code" />
      <p className="text-sm">
        Cannot scan it? Enter this key instead:{' '}
        <code data-testid="mfa-secret" className="font-mono break-all">
          {setup.secret}
        </code>
      </p>
      <Form
        submit="Turn on"
        onSubmit={async (values) => {
          const result = await confirmed(() => api<Schemas['RecoveryCodesResponse']>('POST', '/me/mfa/enable', values))
          setCodes(result.recovery_codes)
          setSetup(undefined)
          await refresh()
        }}
      >
        <Field label="Code" name="code" inputMode="numeric" autoComplete="one-time-code" pattern="[0-9]{6}" required />
      </Form>
    </div>
  )
}

function Password() {
  const [changed, setChanged] = useState(false)
  return (
    <div className="max-w-sm space-y-4">
      {changed && <Notice kind="success">Password changed. Other devices were signed out.</Notice>}
      <Form
        submit="Change password"
        onSubmit={async (values) => {
          setChanged(false)
          await api('PUT', '/me/password', values)
          setChanged(true)
        }}
      >
        <Field
          label="Current password"
          name="current_password"
          type="password"
          autoComplete="current-password"
          required
        />
        <Field
          label="New password"
          hint="At least 12 characters."
          name="new_password"
          type="password"
          autoComplete="new-password"
          minLength={12}
          maxLength={128}
          required
        />
      </Form>
    </div>
  )
}

function Sessions() {
  const load = useCallback(() => api<Schemas['SessionInfo'][]>('GET', '/me/sessions'), [])
  const sessions = useLoad(load)
  return (
    <Loaded {...sessions}>
      {(items) => (
        <Table head={['Browser', 'Address', 'Last used', '']}>
          {items.map((session) => (
            <tr key={session.id}>
              <td className="max-w-xs break-words">{session.user_agent || 'Unknown'}</td>
              <td>{session.ip ?? 'Unknown'}</td>
              <td>{formatTime(session.last_seen_at)}</td>
              <td>
                {session.current ? (
                  'This device'
                ) : (
                  <ActionButton
                    action={async () => {
                      await api('DELETE', `/me/sessions/${session.id}`)
                      sessions.reload()
                    }}
                  >
                    Sign out
                  </ActionButton>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
    </Loaded>
  )
}

function ConfirmEmail() {
  const [sent, setSent] = useState(false)
  if (sent) return <Notice kind="success">A link is on its way. Look in the spam folder too.</Notice>
  return (
    <div className="space-y-4">
      <p>Not confirmed yet. Open the link in the email that we sent you.</p>
      <ActionButton
        action={async () => {
          await api('POST', '/me/email/verification')
          setSent(true)
        }}
      >
        Send it again
      </ActionButton>
    </div>
  )
}

export function Account() {
  const me = useMe()
  return (
    <>
      <PageTitle title="Your account" />
      <p className="mt-1 text-slate-600">
        {me.display_name}, {me.email}
      </p>
      {me.email_available && !me.email_verified && (
        <Section title="Email address">
          <ConfirmEmail />
        </Section>
      )}
      <Section title="Two-step verification">
        <TwoStep />
      </Section>
      <Section title="Password">
        <Password />
      </Section>
      <Section title="Signed-in devices">
        <Sessions />
      </Section>
    </>
  )
}
