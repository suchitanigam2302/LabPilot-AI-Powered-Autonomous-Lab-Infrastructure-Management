import { useEffect } from 'react'

/** Repeat a refresh while the page is visible. */
export function usePolling(refresh: () => void, seconds = 30) {
  useEffect(() => {
    const timer = setInterval(() => {
      if (!document.hidden) refresh()
    }, seconds * 1000)
    return () => clearInterval(timer)
  }, [refresh, seconds])
}
