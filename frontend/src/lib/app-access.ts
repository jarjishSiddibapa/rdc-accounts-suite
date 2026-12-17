import type { AuthUser } from './auth-context'

/** Whether this person may see and open an application: it is switched on, and they were given it (admins have all). */
export function canOpenApp(user: AuthUser | null, appKey: string): boolean {
  if (!user || user.inactive_apps?.includes(appKey)) return false
  return user.role === 'admin' || Boolean(user.allowed_apps?.includes(appKey))
}
