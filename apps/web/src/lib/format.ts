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
