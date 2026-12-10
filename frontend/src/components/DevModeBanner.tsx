import { Link } from 'react-router-dom'
import { FlaskConical } from 'lucide-react'
import { useAuth } from '@/lib/auth-context'
import { useDevMode } from '@/lib/devMode'

/** Shown to admins on every page while dev mode is on, so it is never forgotten. */
export function DevModeBanner() {
  const { user } = useAuth()
  const status = useDevMode(user?.role === 'admin')
  if (!status?.on) return null
  return (
    <div
      role="status"
      data-testid="dev-mode-banner"
      className="flex flex-col gap-2 rounded-2xl border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-sm text-amber-700 sm:flex-row sm:items-center sm:justify-between"
    >
      <span className="flex items-start gap-2">
        <FlaskConical className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        <span>
          <strong className="font-semibold">Dev mode is on.</strong> This server sends no automatic alerts or
          scheduled mails.
        </span>
      </span>
      <Link to="/admin/system" className="shrink-0 font-semibold underline underline-offset-2">
        Change
      </Link>
    </div>
  )
}
