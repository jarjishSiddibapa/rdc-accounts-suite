import { useEffect, useState } from 'react'
import { get, put } from '@/lib/api'

/** Dev mode: an admin switch, per server, that stops every automatic alert and scheduled mail. */
export interface DevModeStatus {
  on: boolean
  changed_at: string | null
  changed_by: string | null
}

const CHANGED_EVENT = 'accounts-suite:dev-mode-changed'

export async function setDevMode(on: boolean): Promise<DevModeStatus> {
  const result = await put<DevModeStatus>('/admin/dev-mode', { on })
  window.dispatchEvent(new CustomEvent<DevModeStatus>(CHANGED_EVENT, { detail: result }))
  return result
}

/** The current setting, for admins only (null while loading, for others, or when it cannot be read). Follows a
 * change made on this page at once. */
export function useDevMode(enabled: boolean): DevModeStatus | null {
  const [status, setStatus] = useState<DevModeStatus | null>(null)
  useEffect(() => {
    if (!enabled) {
      setStatus(null)
      return
    }
    let live = true
    get<DevModeStatus>('/admin/dev-mode')
      .then((s) => {
        if (live) setStatus(s)
      })
      .catch(() => {
        if (live) setStatus(null)
      })
    const onChange = (event: Event) => setStatus((event as CustomEvent<DevModeStatus>).detail)
    window.addEventListener(CHANGED_EVENT, onChange)
    return () => {
      live = false
      window.removeEventListener(CHANGED_EVENT, onChange)
    }
  }, [enabled])
  return status
}
