import type { Role } from '../api/client'

export const roleNames: Record<Role, string> = {
  org_admin: 'Organization administrator',
  lab_admin: 'Lab administrator',
  technician: 'Technician',
  viewer: 'Viewer',
}

const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: 'medium', timeStyle: 'short' })
export const formatTime = (value: string) => dateTime.format(new Date(value))

export function formatMinutes(minutes: number): string {
  if (minutes < 60) return `${minutes} minutes`
  const hours = minutes / 60
  return hours === 1 ? '1 hour' : `${hours} hours`
}

export function formatAgo(value: string, now = Date.now()): string {
  const minutes = Math.floor((now - new Date(value).getTime()) / 60_000)
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 48) return `${hours} h ago`
  return `${Math.floor(hours / 24)} days ago`
}

export const formatPercent = (value: number | null | undefined) => (value == null ? 'No data' : `${Math.round(value)}%`)

export const formatBytes = (value: number) =>
  value >= 1024 ** 3 ? `${Math.round(value / 1024 ** 3)} GB` : `${Math.round(value / 1024 ** 2)} MB`

/** A readable name for a technical one, such as "min_age_days". */
export const humanize = (name: string) => {
  const words = name.replaceAll('_', ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

export function formatDuration(from: string, to: string | null, now = Date.now()): string {
  const minutes = Math.round(((to ? Date.parse(to) : now) - Date.parse(from)) / 60_000)
  if (minutes < 1) return 'under 1 min'
  if (minutes < 60) return `${minutes} min`
  const hours = Math.floor(minutes / 60)
  return hours < 48 ? `${hours} h ${minutes % 60} min` : `${Math.round(hours / 24)} days`
}
