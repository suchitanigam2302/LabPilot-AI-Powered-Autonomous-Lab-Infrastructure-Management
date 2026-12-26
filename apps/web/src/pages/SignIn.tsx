import { useState, type ReactNode } from 'react'
import { Link, Navigate, useLocation, useNavigate } from 'react-router'
import { api, type Schemas } from '../api/client'
import { Button, Field, Form, Loaded } from '../components/ui'
import { roleNames } from '../lib/format'
import { useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'

const PASSWORD_HINT = 'At least 12 characters. Do not include your name or email address.'

export function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="mx-auto max-w-md px-4 py-10 sm:py-16">
      <title>{`${title} · AI Lab Autopilot`}</title>
      <div className="rounded-lg border border-slate-200 bg-white p-6 sm:p-8">
        <p className="text-sm font-medium text-slate-600">AI Lab Autopilot</p>
        <h1 className="mt-1 mb-6 text-2xl font-semibold">{title}</h1>
        {children}
      </div>
    </main>
  )
}

export function SignIn() {
  const { me, refresh } = useSession()
  const navigate = useNavigate()
  const next = (useLocation().state as { next?: string } | null)?.next ?? '/'
  const [step, setStep] = useState<'password' | 'code' | 'recovery'>('password')
  if (me) return <Navigate to={next} replace />

  if (step === 'password') {
    return (
      <Card title="Sign in">
        <Form
          key="password"
          submit="Sign in"
          onSubmit={async (values) => {
            const result = await api<Schemas['LoginResponse']>('POST', '/auth/login', values)
            if (result.status === 'mfa_required') return setStep('code')
            await refresh()
            await navigate(next)
          }}
        >
          <Field label="Email" name="email" type="email" autoComplete="username" required autoFocus />
          <Field label="Password" name="password" type="password" autoComplete="current-password" required />
        </Form>
        <p className="mt-6 text-sm">
          New here?{' '}
          <Link className="text-sky-800 underline" to="/register">
            Create an account
          </Link>
        </p>
      </Card>
    )
  }

  const recovery = step === 'recovery'
  return (
    <Card title="Two-step verification">
      <Form
        key={step}
        submit="Verify"
        onSubmit={async (values) => {
          await api('POST', '/auth/mfa/verify', values)
          await refresh()
          await navigate(next)
        }}
      >
        {recovery ? (
          <Field label="Recovery code" name="recovery_code" autoComplete="off" required autoFocus />
        ) : (
          <Field
            label="Code"
            hint="Enter the 6-digit code from your authenticator app."
            name="code"
            inputMode="numeric"
            autoComplete="one-time-code"
            pattern="[0-9]{6}"
            required
            autoFocus
          />
        )}
      </Form>
      <div className="mt-6 flex gap-3">
        <Button look="secondary" onClick={() => setStep(recovery ? 'code' : 'recovery')}>
          {recovery ? 'Use the app' : 'Use a recovery code'}
        </Button>
        <Button look="secondary" onClick={() => setStep('password')}>
          Start again
        </Button>
      </div>
    </Card>
  )
}

export function Register() {
  const { me, refresh } = useSession()
  if (me) return <Navigate to="/" replace />
  return (
    <Card title="Create an account">
      <Form
        submit="Create account"
        onSubmit={async (values) => {
          await api('POST', '/auth/register', values)
          await refresh()
        }}
      >
        <Field label="Name" name="display_name" autoComplete="name" required maxLength={100} autoFocus />
        <Field label="Email" name="email" type="email" autoComplete="username" required />
        <Field
          label="Password"
          hint={PASSWORD_HINT}
          name="password"
          type="password"
          autoComplete="new-password"
          minLength={12}
          maxLength={128}
          required
        />
      </Form>
      <p className="mt-6 text-sm">
        Have an account?{' '}
        <Link className="text-sky-800 underline" to="/sign-in">
          Sign in
        </Link>
      </p>
    </Card>
  )
}

export function AcceptInvitation() {
  const { me, refresh } = useSession()
  const navigate = useNavigate()
  // The token is in the URL fragment, which browsers never send to servers.
  const [token] = useState(() => window.location.hash.slice(1))
  const [load] = useState(() => () => api<Schemas['InvitationPreview']>('POST', '/invitations/preview', { token }))
  const preview = useLoad(load)

  async function accept(details: Record<string, string>) {
    await api('POST', '/invitations/accept', { token, ...details })
    await refresh()
    await navigate('/')
  }

  return (
    <Card title="Join an organization">
      <Loaded {...preview}>
        {(invitation) => (
          <>
            <p className="mb-6">
              You are invited to <strong>{invitation.organization_name}</strong> as{' '}
              {roleNames[invitation.role].toLowerCase()}, using {invitation.email}.
            </p>
            {me && <Form submit="Accept invitation" onSubmit={accept} />}
            {!me && invitation.account_exists && (
              <Link className="text-sky-800 underline" to="/sign-in" state={{ next: `/invite#${token}` }}>
                Sign in to accept
              </Link>
            )}
            {!me && !invitation.account_exists && (
              <Form submit="Create account and join" onSubmit={accept}>
                <Field label="Name" name="display_name" autoComplete="name" required maxLength={100} />
                <Field
                  label="Password"
                  hint={PASSWORD_HINT}
                  name="password"
                  type="password"
                  autoComplete="new-password"
                  minLength={12}
                  maxLength={128}
                  required
                />
              </Form>
            )}
          </>
        )}
      </Loaded>
    </Card>
  )
}
