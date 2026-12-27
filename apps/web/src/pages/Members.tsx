import { useCallback, useState } from 'react'
import { api, listAll, type Role, type Schemas } from '../api/client'
import {
  ActionButton,
  Button,
  Card,
  CopyBox,
  Field,
  Form,
  Loaded,
  Notice,
  PageTitle,
  Section,
  Select,
  Table,
} from '../components/ui'
import { formatTime, roleNames } from '../lib/format'
import { useMe, useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { useOrganization } from './Organization'

type Lab = Schemas['Lab']
type Member = Schemas['Member']
type RoleScope = Schemas['RoleScope']
const roles = Object.keys(roleNames) as Role[]

/** Chooses one role and where it applies. */
function RoleFields({ labs, initial }: { labs: Lab[]; initial?: RoleScope }) {
  const [role, setRole] = useState<Role>(initial?.role ?? 'technician')
  return (
    <>
      <Select label="Role" name="role" value={role} onChange={(e) => setRole(e.target.value as Role)}>
        {roles.map((name) => (
          <option key={name} value={name}>
            {roleNames[name]}
          </option>
        ))}
      </Select>
      {role !== 'org_admin' && (
        <Select label="Applies to" name="lab_id" defaultValue={initial?.lab_id ?? ''}>
          <option value="">All labs</option>
          {labs.map((lab) => (
            <option key={lab.id} value={lab.id}>
              {lab.name}
            </option>
          ))}
        </Select>
      )}
    </>
  )
}

const readRole = (values: Record<string, string>) => ({
  role: values.role,
  lab_id: values.lab_id || null,
})

function RoleEditor({
  member,
  labs,
  save,
}: {
  member: Member
  labs: Lab[]
  save: (roles: RoleScope[]) => Promise<void>
}) {
  const [draft, setDraft] = useState(member.roles)
  const labName = (id: string | null | undefined) =>
    id ? (labs.find((lab) => lab.id === id)?.name ?? 'an archived lab') : 'all labs'
  return (
    <div className="max-w-sm space-y-4">
      <ul className="space-y-2">
        {draft.map((scope) => (
          <li key={scope.lab_id ?? 'all'} className="flex items-center justify-between gap-3">
            {roleNames[scope.role]}, {labName(scope.lab_id)}
            <Button
              look="secondary"
              aria-label={`Remove ${roleNames[scope.role]}, ${labName(scope.lab_id)}`}
              onClick={() => setDraft(draft.filter((r) => r !== scope))}
            >
              Remove
            </Button>
          </li>
        ))}
      </ul>
      <Form
        submit="Add role"
        onSubmit={async (values) => {
          const added = readRole(values) as RoleScope
          // One role per lab, so a new choice replaces the old one.
          setDraft([...draft.filter((r) => (r.lab_id ?? null) !== added.lab_id), added])
        }}
      >
        <RoleFields labs={labs} />
      </Form>
      <ActionButton
        look="primary"
        action={() => {
          if (draft.length === 0) throw new Error('Add at least one role, or remove the person.')
          return save(draft)
        }}
      >
        Save roles
      </ActionButton>
    </div>
  )
}

export function Members() {
  const { path } = useOrganization()
  const me = useMe()
  const { confirmed, refresh } = useSession()
  const load = useCallback(
    async () => ({
      members: await listAll<Member>(`${path}/members`),
      invitations: await listAll<Schemas['Invitation']>(`${path}/invitations`),
      labs: await listAll<Lab>(`${path}/labs`),
    }),
    [path],
  )
  const people = useLoad(load)
  const [editing, setEditing] = useState<string>()
  const [link, setLink] = useState<{ email: string; url: string; emailed: boolean }>()

  return (
    <>
      <PageTitle title="People" />
      <Loaded {...people}>
        {({ members, invitations, labs }) => {
          const describe = (scopes: RoleScope[]) =>
            scopes
              .map((r) => {
                const lab = labs.find((l) => l.id === r.lab_id)?.name ?? 'archived lab'
                return r.lab_id ? `${roleNames[r.role]} (${lab})` : roleNames[r.role]
              })
              .join(', ')
          return (
            <>
              <Card>
                <Table head={['Person', 'Role', 'Two-step verification', '']}>
                  {members.map((member) => (
                    <tr key={member.user_id}>
                      <td>
                        <span className="font-medium">{member.display_name}</span>
                        <span className="block text-slate-600">{member.email}</span>
                      </td>
                      <td>
                        {editing === member.user_id ? (
                          <RoleEditor
                            member={member}
                            labs={labs}
                            save={async (next) => {
                              await confirmed(() =>
                                api('PUT', `${path}/members/${member.user_id}/roles`, { roles: next }),
                              )
                              setEditing(undefined)
                              people.reload()
                              if (member.user_id === me.id) await refresh()
                            }}
                          />
                        ) : (
                          describe(member.roles)
                        )}
                      </td>
                      <td>{member.mfa_enabled ? 'On' : 'Off'}</td>
                      <td>
                        <div className="flex flex-wrap gap-2">
                          <Button
                            look="secondary"
                            onClick={() => setEditing(editing === member.user_id ? undefined : member.user_id)}
                          >
                            {editing === member.user_id ? 'Cancel' : 'Change role'}
                          </Button>
                          <ActionButton
                            look="danger"
                            confirm={`Remove ${member.display_name} from this organization?`}
                            action={async () => {
                              await confirmed(() => api('DELETE', `${path}/members/${member.user_id}/roles`))
                              people.reload()
                              if (member.user_id === me.id) await refresh()
                            }}
                          >
                            Remove
                          </ActionButton>
                        </div>
                      </td>
                    </tr>
                  ))}
                </Table>
              </Card>

              <Section title="Invite a person">
                <div className="max-w-md space-y-4">
                  {link && (
                    <Notice kind="success">
                      <p className="mb-3">
                        {link.emailed
                          ? `An email is on its way to ${link.email}. If it does not arrive, send this link yourself.`
                          : `Send this link to ${link.email} yourself.`}{' '}
                        It works once, for 7 days, and is not shown again.
                      </p>
                      <CopyBox label="Invitation link" value={link.url} />
                    </Notice>
                  )}
                  <Form
                    submit="Create invitation"
                    onSubmit={async (values) => {
                      const created = await confirmed(() =>
                        api<Schemas['CreatedInvitation']>('POST', `${path}/invitations`, {
                          email: values.email,
                          ...readRole(values),
                        }),
                      )
                      const url = `${window.location.origin}/invite#${created.token}`
                      setLink({ email: created.email, url, emailed: created.emailed })
                      people.reload()
                    }}
                  >
                    <Field label="Email" name="email" type="email" required />
                    <RoleFields labs={labs} />
                  </Form>
                </div>
              </Section>

              {invitations.length > 0 && (
                <Section title="Waiting invitations">
                  <Table head={['Email', 'Role', 'Expires', '']}>
                    {invitations.map((invitation) => (
                      <tr key={invitation.id}>
                        <td>{invitation.email}</td>
                        <td>{describe([invitation])}</td>
                        <td>{formatTime(invitation.expires_at)}</td>
                        <td>
                          <ActionButton
                            action={async () => {
                              await api('DELETE', `${path}/invitations/${invitation.id}`)
                              people.reload()
                            }}
                          >
                            Withdraw
                          </ActionButton>
                        </td>
                      </tr>
                    ))}
                  </Table>
                </Section>
              )}
            </>
          )
        }}
      </Loaded>
    </>
  )
}
