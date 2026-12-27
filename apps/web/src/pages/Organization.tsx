import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, NavLink, Outlet, useLocation, useOutletContext, useParams } from 'react-router'
import { api, type MyOrganization, type Schemas } from '../api/client'
import { Button, Notice } from '../components/ui'
import { formatTime } from '../lib/format'
import { useMe } from '../lib/session'
import { useLoad } from '../lib/useLoad'
import { usePolling } from '../lib/usePolling'

type Overview = {
  data: Schemas['Dashboard'] | undefined
  error: Error | undefined
  reload: () => void
}
type Context = {
  organization: MyOrganization
  isAdmin: boolean
  /** Whether the person has more than read access somewhere. */
  isStaff: boolean
  path: string
  overview: Overview
}
export const useOrganization = () => useOutletContext<Context>()

function Workspace({ organization }: { organization: MyOrganization }) {
  const path = `/orgs/${organization.id}`
  const isAdmin = organization.roles.some((r) => r.role === 'org_admin')
  const isStaff = organization.roles.some((r) => r.role !== 'viewer')
  const load = useCallback(() => api<Schemas['Dashboard']>('GET', `${path}/dashboard`), [path])
  const overview = useLoad(load)
  usePolling(overview.reload)
  const location = useLocation()
  // Opening a page refreshes the counts in the menu, so they never contradict the page.
  const shown = useRef(location.key)
  const { reload } = overview
  useEffect(() => {
    if (shown.current === location.key) return
    shown.current = location.key
    reload()
  }, [location.key, reload])
  // The menu closes by itself when another page opens.
  const [menuFor, setMenuFor] = useState<string>()
  const open = menuFor === location.key

  const alerts = overview.data && overview.data.alerts.critical + overview.data.alerts.warning
  const groups: [string, [to: string, name: string, count?: number, about?: string][]][] = [
    [
      'Monitor',
      [
        ['dashboard', 'Dashboard'],
        ['labs', 'Labs'],
        ['computers', 'Computers'],
        ['alerts', 'Alerts', alerts, 'active'],
      ],
    ],
    [
      'Act',
      [
        ['assistant', 'AI assistant'],
        ['maintenance', 'Maintenance', overview.data?.pending_for_you, 'waiting for you'],
      ],
    ],
    [
      'Manage',
      [
        ...(isStaff ? [['ai', 'AI access'] as [string, string]] : []),
        ...(isAdmin
          ? ([
              ['members', 'People'],
              ['support', 'Support access'],
              ['audit', 'Audit log'],
              ['settings', 'Settings'],
            ] as [string, string][])
          : []),
      ],
    ],
  ]
  const context: Context = { organization, isAdmin, isStaff, path, overview }
  return (
    <div className="mx-auto w-full max-w-[90rem] lg:grid lg:grid-cols-[15rem_minmax(0,1fr)]">
      <div className="border-b border-slate-200 bg-white px-4 py-3 lg:sticky lg:top-0 lg:h-dvh lg:overflow-y-auto lg:border-r lg:border-b-0 lg:py-6 print:hidden">
        <div className="flex items-center justify-between gap-4">
          <p data-testid="organization" className="min-w-0 px-2 font-semibold break-words">
            {organization.name}
          </p>
          <Button
            look="secondary"
            className="lg:hidden"
            aria-expanded={open}
            aria-controls="organization-menu"
            onClick={() => setMenuFor(open ? undefined : location.key)}
          >
            Menu
          </Button>
        </div>
        <nav id="organization-menu" aria-label="Organization" className={`mt-4 lg:block ${open ? '' : 'hidden'}`}>
          {groups.map(
            ([group, links]) =>
              links.length > 0 && (
                <div key={group} className="mb-5">
                  <p className="mb-1 px-2 text-xs font-medium text-slate-600">{group}</p>
                  <ul>
                    {links.map(([to, name, count, about]) => (
                      <li key={to}>
                        <NavLink
                          to={`${path}/${to}`}
                          className={({ isActive }) =>
                            `flex items-center justify-between rounded-md px-2 py-2 text-sm focus-visible:outline-2 focus-visible:outline-sky-700 ${isActive ? 'bg-sky-100 font-semibold text-sky-950' : 'text-slate-700 hover:bg-slate-100 hover:text-slate-900'}`
                          }
                        >
                          {name}
                          {!!count && (
                            <span className="rounded-full bg-slate-800 px-2 text-xs leading-5 font-medium text-white">
                              {count}
                              <span className="sr-only"> {about}</span>
                            </span>
                          )}
                        </NavLink>
                      </li>
                    ))}
                  </ul>
                </div>
              ),
          )}
        </nav>
      </div>
      <main id="content" className="min-w-0 px-4 py-6 sm:px-8 sm:py-8 print:p-0">
        {organization.support_expires_at && (
          <div className="mb-6">
            <Notice kind="info">
              Read-only support access until {formatTime(organization.support_expires_at)}. The organization can see
              everything you open.
            </Notice>
          </div>
        )}
        {overview.data?.checks_delayed && (
          <div className="mb-6">
            <Notice kind="error">
              The automatic checks are delayed. Readings still arrive, but new problems and alerts may be missing here.
            </Notice>
          </div>
        )}
        <Outlet context={context} />
      </main>
    </div>
  )
}

export function OrganizationLayout() {
  const { orgId } = useParams()
  const me = useMe()
  const organization = me.organizations.find((o) => o.id === orgId)
  if (organization && !organization.mfa_setup_required) {
    // A new key, so nothing of one organization is ever shown in another.
    return <Workspace key={organization.id} organization={organization} />
  }
  return (
    <main id="content" className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-8">
      {organization ? (
        <>
          <h1 className="mb-6 text-2xl font-semibold">{organization.name}</h1>
          <Notice kind="info">
            This organization requires two-step verification for your role.{' '}
            <Link className="underline" to="/account">
              Set it up
            </Link>{' '}
            to continue.
          </Notice>
        </>
      ) : (
        <Notice kind="error">This organization does not exist, or you cannot access it.</Notice>
      )}
    </main>
  )
}
