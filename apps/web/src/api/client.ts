import type { components } from './schema'

export type Schemas = components['schemas']
export type Me = Schemas['Me']
export type MyOrganization = Schemas['MyOrganization']
export type Role = Schemas['Role']
export type Page<T> = { items: T[]; next_cursor: string | null }

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message)
  }
}

// Kept in memory only. It is useless without the session cookie, which scripts cannot read.
let csrfToken = ''
export function setCsrfToken(token: string) {
  csrfToken = token
}

type Problem = { code?: string; detail?: string; errors?: { loc: (string | number)[]; message: string }[] }

export async function api<T = void>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response
  try {
    response = await fetch(`/api/v1${path}`, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new ApiError(0, 'network', 'The server cannot be reached. Check your connection.')
  }
  if (response.ok) return (response.status === 204 ? undefined : await response.json()) as T
  const problem = (await response.json().catch(() => ({}))) as Problem
  const field = problem.errors?.[0]
  throw new ApiError(
    response.status,
    problem.code ?? 'unknown',
    problem.detail ??
      (field
        ? `${String(field.loc.at(-1)).replaceAll('_', ' ')}: ${field.message}`
        : 'Something went wrong. Try again.'),
  )
}

/** Load every page of a list. Lists here are small: labs, members and requests. */
export async function listAll<T>(path: string): Promise<T[]> {
  const items: T[] = []
  let cursor: string | null = null
  do {
    const query: string = (path.includes('?') ? '&' : '?') + (cursor ? `limit=200&cursor=${cursor}` : 'limit=200')
    const page: Page<T> = await api('GET', `${path}${query}`)
    items.push(...page.items)
    cursor = page.next_cursor
  } while (cursor)
  return items
}
