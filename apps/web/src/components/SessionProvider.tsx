import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ApiError, api, setCsrfToken, type Me } from '../api/client'
import { SessionContext, type SessionState } from '../lib/session'
import { Button, Field, Form } from './ui'

type Waiting = { resolve: () => void; reject: (reason: Error) => void }

async function loadMe(): Promise<Me | null> {
  const me = await api<Me>('GET', '/me').catch((error: unknown) => {
    if (error instanceof ApiError && error.status === 401) return null
    throw error
  })
  setCsrfToken(me?.csrf_token ?? '')
  return me
}

function PasswordDialog({ waiting, close }: { waiting: Waiting; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => dialog.current?.showModal(), [])
  function cancel() {
    waiting.reject(new Error('Cancelled. Nothing was changed.'))
    close()
  }
  return (
    <dialog
      ref={dialog}
      aria-labelledby="confirm-title"
      className="m-auto w-full max-w-sm rounded-lg p-6 backdrop:bg-slate-900/50"
      // Sent when the person presses Escape.
      onCancel={cancel}
    >
      <h2 id="confirm-title" className="mb-4 text-lg font-semibold">
        Confirm it’s you
      </h2>
      <Form
        submit="Continue"
        onSubmit={async ({ password }) => {
          await api('POST', '/auth/reauthenticate', { password })
          waiting.resolve()
          close()
        }}
      >
        <Field label="Password" name="password" type="password" autoComplete="current-password" required />
      </Form>
      <Button look="secondary" className="mt-3" onClick={cancel}>
        Cancel
      </Button>
    </dialog>
  )
}

export function SessionProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>()
  const [waiting, setWaiting] = useState<Waiting>()

  useEffect(() => {
    // Without a server there is no session, so show the sign-in page and its errors.
    loadMe().then(setMe, () => setMe(null))
  }, [])

  const refresh = useCallback(async () => {
    const next = await loadMe()
    setMe(next)
    return next
  }, [])

  const confirmed = useCallback(async <T,>(action: () => Promise<T>): Promise<T> => {
    try {
      return await action()
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== 'reauthentication_required') throw error
      await new Promise<void>((resolve, reject) => setWaiting({ resolve, reject }))
      return action()
    }
  }, [])

  const value = useMemo<SessionState>(() => ({ me, refresh, confirmed }), [me, refresh, confirmed])

  return (
    <SessionContext value={value}>
      {children}
      {waiting && <PasswordDialog waiting={waiting} close={() => setWaiting(undefined)} />}
    </SessionContext>
  )
}
