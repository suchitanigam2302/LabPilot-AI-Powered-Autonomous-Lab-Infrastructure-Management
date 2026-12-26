import { BrowserRouter, Link, Navigate, Outlet, Route, Routes, useLocation } from 'react-router'
import { api } from './api/client'
import { SessionProvider } from './components/SessionProvider'
import { ActionButton, Notice } from './components/ui'
import { useSession } from './lib/session'
import { Account } from './pages/Account'
import { AuditLog, Settings } from './pages/Admin'
import { AiAccess } from './pages/AiAccess'
import { Computer, Report } from './pages/Computer'
import { Computers } from './pages/Computers'
import { Home } from './pages/Home'
import { Labs } from './pages/Labs'
import { Maintenance, MaintenanceRequest, MaintenanceSettings } from './pages/Maintenance'
import { Members } from './pages/Members'
import { OrganizationLayout } from './pages/Organization'
import { AcceptInvitation, Register, SignIn } from './pages/SignIn'
import { SupportAccess, SupportRequests } from './pages/Support'

function SignedIn() {
  const { me, refresh } = useSession()
  const location = useLocation()
  if (me === undefined) return <p className="p-8 text-slate-600">Loading…</p>
  if (me === null) return <Navigate to="/sign-in" replace state={{ next: location.pathname }} />
  return (
    <>
      <header className="border-b border-slate-300 print:hidden">
        <nav aria-label="Main" className="mx-auto flex max-w-5xl flex-wrap items-center gap-6 px-6 py-3 text-sm">
          <Link to="/" className="mr-auto font-semibold">
            AI Lab Autopilot
          </Link>
          {me.is_support && <Link to="/support">Support requests</Link>}
          <Link to="/account">{me.display_name}</Link>
          <ActionButton
            action={async () => {
              await api('POST', '/auth/logout')
              await refresh()
            }}
          >
            Sign out
          </ActionButton>
        </nav>
      </header>
      <main className="mx-auto max-w-5xl px-6 py-10">
        <Outlet />
      </main>
    </>
  )
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/sign-in" element={<SignIn />} />
      <Route path="/register" element={<Register />} />
      <Route path="/invite" element={<AcceptInvitation />} />
      <Route element={<SignedIn />}>
        <Route index element={<Home />} />
        <Route path="account" element={<Account />} />
        <Route path="support" element={<SupportRequests />} />
        <Route path="orgs/:orgId" element={<OrganizationLayout />}>
          <Route index element={<Navigate to="labs" replace />} />
          <Route path="labs" element={<Labs />} />
          <Route path="computers" element={<Computers />} />
          <Route path="computers/:computerId" element={<Computer />} />
          <Route path="computers/:computerId/report" element={<Report />} />
          <Route path="maintenance" element={<Maintenance />} />
          <Route path="maintenance/settings" element={<MaintenanceSettings />} />
          <Route path="maintenance/:requestId" element={<MaintenanceRequest />} />
          <Route path="ai" element={<AiAccess />} />
          <Route path="members" element={<Members />} />
          <Route path="support" element={<SupportAccess />} />
          <Route path="audit" element={<AuditLog />} />
          <Route path="settings" element={<Settings />} />
        </Route>
        <Route path="*" element={<Notice kind="error">This page does not exist.</Notice>} />
      </Route>
    </Routes>
  )
}

export function App() {
  return (
    <BrowserRouter>
      <SessionProvider>
        <div className="min-h-dvh bg-white text-slate-900">
          <AppRoutes />
        </div>
      </SessionProvider>
    </BrowserRouter>
  )
}
