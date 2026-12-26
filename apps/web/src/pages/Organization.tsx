import { Link, NavLink, Outlet, useOutletContext, useParams } from 'react-router'
import type { MyOrganization } from '../api/client'
import { Notice } from '../components/ui'
import { formatTime } from '../lib/format'
import { useMe } from '../lib/session'

type Context = { organization: MyOrganization; isAdmin: boolean; path: string }
export const useOrganization = () => useOutletContext<Context>()

export function OrganizationLayout() {
  const { orgId } = useParams()
  const me = useMe()
  const organization = me.organizations.find((o) => o.id === orgId)
  if (!organization) {
    return <Notice kind="error">This organization does not exist, or you cannot access it.</Notice>
  }
  const isAdmin = organization.roles.some((r) => r.role === 'org_admin')
  const tabs = isAdmin
    ? [
        ['labs', 'Labs'],
        ['computers', 'Computers'],
        ['maintenance', 'Maintenance'],
        ['ai', 'AI access'],
        ['members', 'People'],
        ['support', 'Support access'],
        ['audit', 'Audit log'],
        ['settings', 'Settings'],
      ]
    : [
        ['labs', 'Labs'],
        ['computers', 'Computers'],
        ['maintenance', 'Maintenance'],
        ...(organization.roles.some((r) => r.role !== 'viewer') ? [['ai', 'AI access']] : []),
      ]
  const context: Context = { organization, isAdmin, path: `/orgs/${organization.id}` }
  return (
    <>
      <h1 className="text-2xl font-semibold">{organization.name}</h1>
      {organization.mfa_setup_required ? (
        <div className="mt-6">
          <Notice kind="info">
            This organization requires two-step verification for your role.{' '}
            <Link className="underline" to="/account">
              Set it up
            </Link>{' '}
            to continue.
          </Notice>
        </div>
      ) : (
        <>
          {organization.support_expires_at && (
            <div className="mt-4">
              <Notice kind="info">
                Read-only support access until {formatTime(organization.support_expires_at)}. The
                organization can see everything you open.
              </Notice>
            </div>
          )}
          <nav aria-label="Organization" className="mt-4 flex flex-wrap gap-6 border-b border-slate-300 print:hidden">
            {tabs.map(([to, name]) => (
              <NavLink
                key={to}
                to={`${context.path}/${to}`}
                className={({ isActive }) =>
                  `-mb-px border-b-2 py-2 text-sm font-medium ${isActive ? 'border-sky-800 text-sky-900' : 'border-transparent text-slate-600 hover:text-slate-900'}`
                }
              >
                {name}
              </NavLink>
            ))}
          </nav>
          <div className="mt-6">
            <Outlet context={context} />
          </div>
        </>
      )}
    </>
  )
}
