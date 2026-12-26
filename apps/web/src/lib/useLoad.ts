import { useCallback, useEffect, useState } from 'react'

/** Load data when the component mounts, when the loader changes, and on request. */
export function useLoad<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T>()
  const [error, setError] = useState<Error>()
  const [version, setVersion] = useState(0)

  useEffect(() => {
    let current = true
    load().then(
      (value) => {
        if (!current) return
        setData(value)
        setError(undefined)
      },
      (reason: Error) => {
        if (current) setError(reason)
      },
    )
    return () => {
      current = false
    }
  }, [load, version])

  const reload = useCallback(() => setVersion((v) => v + 1), [])
  return { data, error, reload }
}
