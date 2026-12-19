import { Link } from 'react-router-dom'
import { CalendarDays, Menu, Search } from 'lucide-react'
import { motion, useReducedMotion } from 'motion/react'
import { ThemeToggle } from '@/components/ThemeToggle'
import { useChristmas } from '@/lib/christmas'
import { useAuth } from '@/lib/auth-context'
import { formatIndianDate } from '@/lib/regional'
import { getUserDisplayName, getUserInitials } from '@/lib/user'

export function TopBar({ title, onMenuClick, onFind }: { title: string; onMenuClick?: () => void; onFind?: () => void }) {
  const { enabled } = useChristmas()
  const { user } = useAuth()
  const reduceMotion = useReducedMotion()
  const today = formatIndianDate(new Date(), {
    weekday: 'short',
    day: '2-digit',
    month: 'short',
  })

  return (
    <motion.header
      className="app-topbar glass sticky z-20 flex min-h-[4.5rem] min-w-0 items-center justify-between gap-2 rounded-[1.25rem] px-3 py-3 sm:gap-3 sm:px-5"
      initial={reduceMotion ? false : { opacity: 0, y: -10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.48, ease: [0.16, 1, 0.3, 1] }}
    >
      <div className="flex min-w-0 items-center gap-2">
        <button
          type="button"
          onClick={onMenuClick}
          aria-label="Open navigation"
          aria-controls="primary-navigation"
          className="grid h-11 w-11 shrink-0 place-items-center rounded-xl border border-border bg-surface/55 text-ink-dim transition hover:border-accent/40 hover:bg-surface hover:text-accent xl:hidden"
        >
          <Menu className="h-5 w-5" />
        </button>
        <div className="min-w-0">
          <p className="hidden text-xs font-medium text-ink-faint sm:block">
            Accounts workspace
          </p>
          <h1 title={title} className="line-clamp-2 font-display text-[0.95rem] leading-tight font-semibold tracking-[-0.015em] text-ink sm:line-clamp-1 sm:text-xl sm:leading-normal">
            {title}
          </h1>
        </div>
      </div>
      {enabled && (
        <div aria-hidden="true" className="festoon">
          {[0, 1, 2, 3, 4, 5, 6].map((index) => <i key={index} />)}
        </div>
      )}
      <div className="flex shrink-0 items-center gap-2 sm:gap-3">
        <div className="hidden items-center gap-2 rounded-xl border border-border bg-surface/45 px-3 py-2 text-xs font-medium text-ink-dim 2xl:flex">
          <CalendarDays className="h-3.5 w-3.5 text-accent" />
          {today}
        </div>
        <button
          type="button"
          onClick={onFind}
          aria-label="Find a tool (Ctrl+K)"
          title="Find a tool (Ctrl+K)"
          className="flex h-11 min-w-11 items-center justify-center gap-2 rounded-xl border border-border bg-surface/55 px-3 text-ink-dim transition hover:-translate-y-0.5 hover:border-accent/40 hover:bg-surface hover:text-accent"
        >
          <Search className="h-4 w-4" />
          <kbd className="hidden rounded-md border border-border px-1.5 text-[0.65rem] font-semibold text-ink-faint lg:inline">Ctrl K</kbd>
        </button>
        <ThemeToggle />
        {user && (
          <Link
            to="/settings"
            title="Open profile settings"
            className="flex min-w-0 items-center gap-2 rounded-xl border border-border bg-surface p-1.5 text-sm shadow-[inset_0_1px_0_var(--surface-highlight)] transition duration-200 hover:border-accent/30 xl:pr-3"
          >
            <span className="icon-tile grid h-8 w-8 shrink-0 place-items-center rounded-lg text-xs font-bold">
              {getUserInitials(user)}
            </span>
            <span className="hidden min-w-0 leading-tight xl:block">
              <span className="block max-w-48 truncate font-medium text-ink">{getUserDisplayName(user)}</span>
              {getUserDisplayName(user) !== user.email && (
                <span className="block max-w-48 truncate text-xs text-ink-faint">{user.email}</span>
              )}
            </span>
          </Link>
        )}
      </div>
    </motion.header>
  )
}
