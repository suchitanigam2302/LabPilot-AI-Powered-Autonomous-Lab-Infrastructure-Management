import { useCallback, useEffect, useState } from 'react'
import { ApiError } from '../api/client'

type State<T> = { load?: () => Promise<T>; data?: T; error?: Error }

/**
 * Load data when the component mounts, when the loader changes, and on request.
 *
 * A failed refresh keeps the last data only if the server was unreachable or
 * broken. If the server says no, for example because access ended, nothing old stays.
 */
export function useLoad<T>(load: () => Promise<T>) {
  const [state, setState] = useState<State<T>>({})
  const [version, setVersion] = useState(0)

  useEffect(() => {
    let current = true
    load().then(
      (data) => {
        if (current) setState({ load, data })
      },
      (error: Error) => {
        if (!current) return
        const temporary = error instanceof ApiError && (error.status === 0 || error.status >= 500)
        setState((old) => ({ load, error, data: temporary && old.load === load ? old.data : undefined }))
      },
    )
    return () => {
      current = false
    }
  }, [load, version])

  const reload = useCallback(() => setVersion((v) => v + 1), [])
  return { data: state.data, error: state.error, reload }
}
