import { createContext, useContext } from 'react'
import type { Me } from '../api/client'

export type SessionState = {
  /** Undefined while loading, null when signed out. */
  me: Me | null | undefined
  refresh: () => Promise<Me | null>
  /** Run an action, asking for the password first if the server requires it. */
  confirmed: <T>(action: () => Promise<T>) => Promise<T>
}

export const SessionContext = createContext<SessionState | null>(null)

export function useSession(): SessionState {
  const value = useContext(SessionContext)
  if (!value) throw new Error('useSession needs a SessionProvider')
  return value
}

export function useMe(): Me {
  const { me } = useSession()
  if (!me) throw new Error('useMe needs a signed-in user')
  return me
}
