import { useCallback, useState } from 'react'
import { api, type Schemas } from '../api/client'
import { ActionButton, CopyBox, Field, Form, Loaded, Notice, PageTitle, Section, Select, Table } from '../components/ui'
import { formatAgo, formatTime } from '../lib/format'
import { useSession } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { Reason } from './Monitoring'
import { useOrganization } from './Organization'

type Created = Schemas['CreatedMcpSession']

const read = ['computers:read', 'metrics:read', 'actions:read'] as const
const propose = [...read, 'actions:propose'] as const

export function AiAccess() {
  const { path, isAdmin } = useOrganization()
  const { confirmed } = useSession()
  const load = useCallback(
    () =>
      Promise.all([
        api<Schemas['Organization']>('GET', path),
        api<Schemas['McpSession'][]>('GET', `${path}/mcp-sessions`),
      ]),
    [path],
  )
  const data = useLoad(load)
  const [created, setCreated] = useState<Created>()
  return (
    <>
      <PageTitle
        title="AI access"
        about="Connect your own AI client, such as an assistant on your laptop. The built-in AI assistant does not need this."
      />
      <Loaded {...data}>
        {([{ mcp_access_enabled: enabled }, sessions]) => (
          <>
            <div className="max-w-prose space-y-4">
              <p>
                An AI client that supports MCP can read the condition of your computers and suggest maintenance. It sees
                IDs, numbers and fixed texts, never names of people, computers or labs. It cannot approve or run
                anything.
              </p>
              {!enabled && <Notice kind="info">AI clients are off for this organization.</Notice>}
            </div>
            {enabled && (
              <Section title="Connect an AI client">
                <div className="max-w-xl space-y-4">
                  {created && (
                    <>
                      <Notice kind="success">
                        Copy the token now. It is not shown again, and works until {formatTime(created.expires_at)}.
                      </Notice>
                      <CopyBox label="Server address" value={created.server_url} />
                      <CopyBox label="Token" value={created.token} />
                    </>
                  )}
                  <Form
                    className="max-w-sm space-y-4"
                    submit="Create token"
                    onSubmit={async ({ label, access, hours }) => {
                      const scopes = access === 'propose' ? propose : read
                      const body = { label, scopes, hours: Number(hours) }
                      setCreated(await api<Created>('POST', `${path}/mcp-sessions`, body))
                      data.reload()
                    }}
                  >
                    <Field
                      label="Name of the client"
                      name="label"
                      required
                      maxLength={100}
                      hint="For example, laptop in the lab office."
                    />
                    <Select label="It may" name="access">
                      <option value="read">Read only</option>
                      <option value="propose">Read, and suggest actions for approval</option>
                    </Select>
                    <Select label="Valid for" name="hours">
                      <option value="1">1 hour</option>
                      <option value="4">4 hours</option>
                      <option value="8">8 hours</option>
                    </Select>
                  </Form>
                </div>
              </Section>
            )}
            {sessions.length > 0 && (
              <Section title="Connected clients">
                <Table head={['Client', 'Person', 'May suggest actions', 'Last used', 'Ends', '']}>
                  {sessions.map((session) => (
                    <tr key={session.id}>
                      <td>{session.label}</td>
                      <td>{session.user_name}</td>
                      <td>{session.scopes.includes('actions:propose') ? 'Yes' : 'No'}</td>
                      <td>{session.last_used_at ? formatAgo(session.last_used_at) : 'Never'}</td>
                      <td>{formatTime(session.expires_at)}</td>
                      <td>
                        <ActionButton
                          action={async () => {
                            await api('DELETE', `${path}/mcp-sessions/${session.id}`)
                            if (created?.id === session.id) setCreated(undefined)
                            data.reload()
                          }}
                        >
                          Disconnect
                        </ActionButton>
                      </td>
                    </tr>
                  ))}
                </Table>
              </Section>
            )}
            {isAdmin && (
              <Section title={enabled ? 'Turn AI clients off' : 'Turn AI clients on'}>
                <div className="max-w-prose space-y-4">
                  <p>
                    {enabled
                      ? 'Every connected client stops working at once and stays disconnected.'
                      : 'Technical readings then go to the AI service that each person’s client uses. Technicians and administrators can connect clients. Every call is recorded in the audit log.'}
                  </p>
                  <Form
                    key={String(enabled)}
                    submit={enabled ? 'Turn AI clients off' : 'Turn AI clients on'}
                    onSubmit={async ({ reason }) => {
                      await confirmed(() => api('PUT', `${path}/mcp-access`, { enabled: !enabled, reason }))
                      setCreated(undefined)
                      data.reload()
                    }}
                  >
                    <Reason />
                  </Form>
                </div>
              </Section>
            )}
          </>
        )}
      </Loaded>
    </>
  )
}
