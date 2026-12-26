import { Link, useNavigate } from 'react-router'
import { api, type MyOrganization, type Schemas } from '../api/client'
import { Card, Field, Form, Notice, PageTitle, Section } from '../components/ui'
import { formatTime, roleNames } from '../lib/format'
import { useMe, useSession } from '../lib/session'

function describeAccess(organization: MyOrganization): string {
  if (organization.support_expires_at) {
    return `Support access until ${formatTime(organization.support_expires_at)}`
  }
  const names = new Set(organization.roles.map((r) => roleNames[r.role] + (r.lab_id ? ' for selected labs' : '')))
  return [...names].join(', ')
}

export function Home() {
  const me = useMe()
  const { refresh } = useSession()
  const navigate = useNavigate()
  return (
    <>
      <PageTitle title="Organizations" />
      {me.organizations.length === 0 && (
        <Card>You do not belong to an organization yet. Create one, or ask an administrator for an invitation.</Card>
      )}
      <ul className="space-y-3">
        {me.organizations.map((organization) => (
          <li key={organization.id} className="rounded-lg border border-slate-200 bg-white p-4">
            <Link className="font-medium text-sky-800 underline" to={`/orgs/${organization.id}`}>
              {organization.name}
            </Link>
            <p className="text-sm text-slate-600">{describeAccess(organization)}</p>
          </li>
        ))}
      </ul>
      <Section title="Create an organization">
        {me.mfa_enabled ? (
          <Form
            className="max-w-sm space-y-4"
            submit="Create organization"
            onSubmit={async (values) => {
              const created = await api<Schemas['Organization']>('POST', '/orgs', values)
              await refresh()
              await navigate(`/orgs/${created.id}`)
            }}
          >
            <Field label="Name" name="name" required minLength={2} maxLength={100} />
          </Form>
        ) : (
          <Notice kind="info">
            Administrators need two-step verification.{' '}
            <Link className="underline" to="/account">
              Set it up
            </Link>{' '}
            to create an organization.
          </Notice>
        )}
      </Section>
    </>
  )
}
