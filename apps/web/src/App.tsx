import { BrowserRouter, Link, Navigate, Outlet, Route, Routes, useLocation } from 'react-router'
import { api } from './api/client'
import { ErrorBoundary } from './components/ErrorBoundary'
import { SessionProvider } from './components/SessionProvider'
import { ActionButton, Notice } from './components/ui'
import { useSession } from './lib/session'
import { Account } from './pages/Account'
import { AuditLog, Settings } from './pages/Admin'
import { AiAccess } from './pages/AiAccess'
import { AlertEmail } from './pages/AlertEmail'
import { AlertRules, Alerts } from './pages/Alerts'
import { Assistant, AssistantSettings, DiagnosisPage } from './pages/Assistant'
import { Computer, Report } from './pages/Computer'
import { Computers } from './pages/Computers'
import { Dashboard } from './pages/Dashboard'
import { Home } from './pages/Home'
import { LabPage } from './pages/Lab'
import { Labs } from './pages/Labs'
import { Maintenance, MaintenanceRequest, MaintenanceSettings } from './pages/Maintenance'
import { Members } from './pages/Members'
import { OrganizationLayout } from './pages/Organization'
import { AcceptInvitation, ForgotPassword, Register, ResetPassword, SignIn, VerifyEmail } from './pages/SignIn'
import { SupportAccess, SupportRequests } from './pages/Support'

function SignedIn() {
  const { me, refresh } = useSession()
  const location = useLocation()
  if (me === undefined) return <p className="p-8 text-slate-600">Loading…</p>
  if (me === null) return <Navigate to="/sign-in" replace state={{ next: location.pathname }} />
  return (
    <>
      <a
        href="#content"
        className="sr-only focus:not-sr-only focus:absolute focus:z-10 focus:bg-white focus:px-4 focus:py-2 focus:underline"
      >
        Skip to the content
      </a>
      <header className="border-b border-slate-800 bg-slate-900 text-white print:hidden">
        <nav
          aria-label="Main"
          className="mx-auto flex max-w-[90rem] flex-wrap items-center gap-x-6 gap-y-2 px-4 py-2 text-sm sm:px-6 [&_a]:focus-visible:outline-2 [&_a]:focus-visible:outline-offset-2 [&_a]:focus-visible:outline-white"
        >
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
      <Outlet />
    </>
  )
}

/** Pages that do not belong to one organization. */
function Plain() {
  return (
    <main id="content" className="mx-auto w-full max-w-5xl px-4 py-8 sm:px-8">
      <Outlet />
    </main>
  )
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/sign-in" element={<SignIn />} />
      <Route path="/register" element={<Register />} />
      <Route path="/invite" element={<AcceptInvitation />} />
      <Route path="/forgot-password" element={<ForgotPassword />} />
      <Route path="/reset-password" element={<ResetPassword />} />
      <Route path="/verify-email" element={<VerifyEmail />} />
      <Route element={<SignedIn />}>
        <Route element={<Plain />}>
          <Route index element={<Home />} />
          <Route path="account" element={<Account />} />
          <Route path="support" element={<SupportRequests />} />
          <Route path="*" element={<Notice kind="error">This page does not exist.</Notice>} />
        </Route>
        <Route path="orgs/:orgId" element={<OrganizationLayout />}>
          <Route index element={<Navigate to="dashboard" replace />} />
          <Route path="dashboard" element={<Dashboard />} />
          <Route path="labs" element={<Labs />} />
          <Route path="labs/:labId" element={<LabPage />} />
          <Route path="computers" element={<Computers />} />
          <Route path="computers/:computerId" element={<Computer />} />
          <Route path="computers/:computerId/report" element={<Report />} />
          <Route path="alerts" element={<Alerts />} />
          <Route path="alerts/rules" element={<AlertRules />} />
          <Route path="alerts/email" element={<AlertEmail />} />
          <Route path="assistant" element={<Assistant />} />
          <Route path="assistant/settings" element={<AssistantSettings />} />
          <Route path="assistant/:diagnosisId" element={<DiagnosisPage />} />
          <Route path="maintenance" element={<Maintenance />} />
          <Route path="maintenance/settings" element={<MaintenanceSettings />} />
          <Route path="maintenance/:requestId" element={<MaintenanceRequest />} />
          <Route path="ai" element={<AiAccess />} />
          <Route path="members" element={<Members />} />
          <Route path="support" element={<SupportAccess />} />
          <Route path="audit" element={<AuditLog />} />
          <Route path="settings" element={<Settings />} />
          <Route path="*" element={<Notice kind="error">This page does not exist.</Notice>} />
        </Route>
      </Route>
    </Routes>
  )
}

export function App() {
  return (
    <BrowserRouter>
      <SessionProvider>
        <div className="min-h-dvh bg-slate-50 text-slate-900">
          <ErrorBoundary>
            <AppRoutes />
          </ErrorBoundary>
        </div>
      </SessionProvider>
    </BrowserRouter>
  )
}
