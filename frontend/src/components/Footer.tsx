import { useEffect, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { useAuth } from '@/lib/auth-context'
import { get } from '@/lib/api'
import { TOOLS_CATALOG } from '@/lib/toolsCatalog'
import { CreditLine } from '@/components/CreditLine'

export function Footer() {
  const { user } = useAuth()
  const { pathname } = useLocation()
  const [credits, setCredits] = useState<Record<string, string | null>>({})

  // Read again on every page change, so a name an admin has just saved shows without signing in again.
  useEffect(() => {
    if (!user) return
    let cancelled = false
    get<Record<string, string | null>>('/admin/apps/credits')
      .then((data) => {
        if (!cancelled) setCredits(data)
      })
      .catch(() => {
        // Footer stays on the suite-wide default credit if this fails.
      })
    return () => {
      cancelled = true
    }
  }, [user, pathname])

  // The catalogue lists every tool page, so no app can be left without its collaborators here.
  const appKey = TOOLS_CATALOG.find((tool) => tool.to === pathname)?.appKey
  const collaborator = appKey ? credits[appKey] : null

  return (
    <footer className="px-4 pt-3 pb-[max(1rem,env(safe-area-inset-bottom))] text-center text-xs font-medium text-ink-faint">
      <span>RDC Accounts Suite</span>
      <span aria-hidden="true" className="mx-2 text-border">|</span>
      <CreditLine collaborator={collaborator} signed />
    </footer>
  )
}
