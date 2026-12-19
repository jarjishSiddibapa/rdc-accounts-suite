import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { apiUrl, put } from './api'

interface ChristmasSetting {
  enabled: boolean
}

interface ChristmasContextValue extends ChristmasSetting {
  loaded: boolean
  saving: boolean
  error: string
  toggle: () => Promise<void>
}

const ChristmasContext = createContext<ChristmasContextValue | null>(null)

export function ChristmasProvider({ children }: { children: ReactNode }) {
  const [setting, setSetting] = useState<ChristmasSetting | null>(null)
  const [unavailable, setUnavailable] = useState(false)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  const enabled = setting?.enabled ?? false

  useLayoutEffect(() => {
    document.documentElement.toggleAttribute('data-christmas', enabled)
  }, [enabled])

  useEffect(() => {
    if (saving) return
    async function refresh() {
      if (document.hidden || request.current) return
      const controller = new AbortController()
      request.current = controller
      try {
        const response = await fetch(apiUrl('/appearance/christmas'), {
          cache: 'no-store', credentials: 'omit', signal: controller.signal,
        })
        if (!response.ok) throw new Error()
        const data = await response.json()
        if (typeof data.enabled !== 'boolean') throw new Error()
        if (!controller.signal.aborted) {
          setSetting(data)
          setUnavailable(false)
        }
      } catch {
        if (!controller.signal.aborted) setUnavailable(true)
      } finally {
        if (request.current === controller) request.current = null
      }
    }
    refresh()
    const timer = window.setInterval(refresh, 60_000)
    window.addEventListener('focus', refresh)
    document.addEventListener('visibilitychange', refresh)
    return () => {
      request.current?.abort()
      request.current = null
      window.clearInterval(timer)
      window.removeEventListener('focus', refresh)
      document.removeEventListener('visibilitychange', refresh)
    }
  }, [saving])

  async function toggle() {
    if (saving || !setting) return
    request.current?.abort()
    setSaving(true)
    setError('')
    try {
      setSetting(await put<ChristmasSetting>('/admin/christmas-theme', { enabled: !enabled }))
    } catch {
      setError('Could not save the Christmas theme. Please try again.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <ChristmasContext.Provider value={{ enabled, loaded: !!setting && !unavailable, saving,
      error: unavailable ? 'Theme unavailable. Retrying automatically.' : error, toggle }}>
      {children}
    </ChristmasContext.Provider>
  )
}

export function useChristmas() {
  const value = useContext(ChristmasContext)
  if (!value) throw new Error('ChristmasProvider is missing')
  return value
}
