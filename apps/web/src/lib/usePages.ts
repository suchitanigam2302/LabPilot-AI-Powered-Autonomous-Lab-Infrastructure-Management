import { useCallback, useState } from 'react'
import { api, type Page } from '../api/client'
import { useLoad } from './useLoad'

/**
 * The newest entries of a list, and older ones on request.
 *
 * Every refresh reads the shown pages again, so new entries never hide others.
 * Give the component a new `key` when the path changes, to start at the top.
 */
export function usePages<T>(path: string) {
  const [pages, setPages] = useState(1)
  const load = useCallback(async () => {
    const items: T[] = []
    let next: string | null = null
    for (let n = 0; n < pages; n++) {
      const separator = path.includes('?') ? '&' : '?'
      const page: Page<T> = await api('GET', next ? `${path}${separator}cursor=${next}` : path)
      items.push(...page.items)
      next = page.next_cursor
      if (!next) break
    }
    return { items, more: next !== null }
  }, [path, pages])
  const list = useLoad(load)
  return { ...list, showOlder: () => setPages((n) => n + 1) }
}
