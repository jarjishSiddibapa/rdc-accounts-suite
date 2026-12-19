import { useEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { animate, useReducedMotion } from 'motion/react'
import { ArrowRight, History, LayoutGrid, Search, ShieldCheck } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { ChristmasOrnaments } from '@/components/ChristmasOrnaments'
import { DotField } from '@/components/DotField'
import { Reveal, RevealGroup } from '@/components/Reveal'
import { useAuth } from '@/lib/auth-context'
import { canOpenApp } from '@/lib/app-access'
import { formatIndianNumber, getIndianHour } from '@/lib/regional'
import { getUserGreetingName } from '@/lib/user'
import { preloadPage } from '@/lib/page-loaders'
import { recentTools } from '@/lib/recent-tools'
import { searchTools } from '@/lib/tool-search'
import { TOOLS_CATALOG as tools, type Company } from '@/lib/toolsCatalog'
import { cn } from '@/utils/cn'

const COMPANY_FILTERS: Array<{ value: 'All' | Company; label: string }> = [
  { value: 'All', label: 'All Applications' },
  { value: 'RDC', label: 'RDC Applications' },
  { value: 'Ultrafine', label: 'Ultrafine Applications' },
]

const HERO_DOT_BASE: [number, number, number] = [150, 192, 236]
const HERO_DOT_GLOW: [number, number, number] = [29, 106, 134]

/** Counts up to `value` once when the page appears. */
function CountUp({ value }: { value: number }) {
  const reduceMotion = useReducedMotion()
  const ref = useRef<HTMLSpanElement>(null)

  useEffect(() => {
    const node = ref.current
    if (!node) return
    if (reduceMotion || value === 0) {
      node.textContent = formatIndianNumber(value)
      return
    }
    const controls = animate(0, value, {
      duration: 0.9,
      ease: [0.16, 1, 0.3, 1],
      onUpdate: (latest) => {
        node.textContent = formatIndianNumber(Math.round(latest))
      },
    })
    return () => controls.stop()
  }, [value, reduceMotion])

  return <span ref={ref}>{formatIndianNumber(value)}</span>
}

/** Lights the card toward the pointer and tilts it a few degrees. */
function followPointer(event: PointerEvent<HTMLElement>) {
  if (event.pointerType === 'touch') return
  const card = event.currentTarget.querySelector<HTMLElement>('.tool-card')
  if (!card) return
  const rect = card.getBoundingClientRect()
  const px = (event.clientX - rect.left) / rect.width
  const py = (event.clientY - rect.top) / rect.height
  card.style.setProperty('--mx', `${event.clientX - rect.left}px`)
  card.style.setProperty('--my', `${event.clientY - rect.top}px`)
  if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
    card.style.setProperty('--ry', `${((px - 0.5) * 7).toFixed(2)}deg`)
    card.style.setProperty('--rx', `${((0.5 - py) * 5).toFixed(2)}deg`)
  }
}

function releasePointer(event: PointerEvent<HTMLElement>) {
  const card = event.currentTarget.querySelector<HTMLElement>('.tool-card')
  card?.style.setProperty('--rx', '0deg')
  card?.style.setProperty('--ry', '0deg')
}

export default function Dashboard() {
  const { user } = useAuth()
  const [companyFilter, setCompanyFilter] = useState<'All' | Company>('All')

  const accessibleTools = useMemo(() => tools.filter((tool) => canOpenApp(user, tool.appKey)), [user])
  const [query, setQuery] = useState('')
  const navigate = useNavigate()
  const visibleTools = useMemo(
    () =>
      searchTools(
        companyFilter === 'All' ? accessibleTools : accessibleTools.filter((tool) => tool.company === companyFilter),
        query,
      ),
    [accessibleTools, companyFilter, query],
  )
  const recent = useMemo(
    () => (user ? recentTools(user.email) : []).flatMap((path) => accessibleTools.find((tool) => tool.to === path) ?? []),
    [user, accessibleTools],
  )

  const hour = getIndianHour()
  const timeGreeting = hour < 12 ? 'Good morning' : hour < 17 ? 'Good afternoon' : 'Good evening'
  const greetingName = user ? getUserGreetingName(user) : 'there'

  return (
    <AppShell title="Dashboard">
      <Reveal>
        <section className="workspace-hero px-6 py-7 sm:px-8 sm:py-9">
          <DotField
            base={HERO_DOT_BASE}
            glow={HERO_DOT_GLOW}
            baseAlpha={0.3}
            spacing={24}
            reach={150}
            className="[mask-image:linear-gradient(90deg,transparent_8%,#000_62%)]"
          />
          <div className="workspace-welcome relative z-10 flex flex-col justify-between gap-4 md:flex-row md:items-end">
            <div className="max-w-2xl">
              <p className="text-sm font-semibold text-accent">
                Accounts workspace
              </p>
              <h2 className="mt-3 font-display text-[clamp(1.875rem,5vw,2.625rem)] leading-[1.1] font-semibold tracking-[-0.03em] text-ink text-balance">
                {timeGreeting}, {greetingName}
              </h2>
              <p className="mt-3 hidden max-w-xl text-sm leading-6 text-ink-dim lg:block">
                Find a report or open a tool. Press Ctrl + K to search from any page.
              </p>
            </div>
            <ChristmasOrnaments />
            <div className="workspace-summary grid w-full gap-1 p-2 sm:w-auto sm:min-w-64 max-md:border-0 max-md:bg-transparent max-md:p-0">
              <div className="flex items-center gap-3 rounded-xl md:bg-surface md:px-3.5 md:py-3">
                <span className="grid h-10 w-10 place-items-center rounded-xl bg-accent/10 text-accent">
                  <LayoutGrid className="h-4 w-4" strokeWidth={1.9} />
                </span>
                <span data-numeric className="font-display text-2xl font-semibold text-ink"><CountUp value={accessibleTools.length} /></span>
                <span className="text-xs leading-4 text-ink-faint">applications<br />available</span>
              </div>
              <div className="hidden items-center gap-3 px-3.5 py-2.5 text-xs text-ink-dim md:flex">
                <ShieldCheck className="h-4 w-4 text-accent" strokeWidth={1.9} />
                Access tailored to your role
              </div>
            </div>
          </div>
        </section>
      </Reveal>

      <div className="mt-6 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="font-display text-2xl font-semibold tracking-[-0.02em] text-ink">Applications</h2>
        </div>
        <div className="flex min-w-0 flex-wrap items-center gap-2 max-sm:w-full">
          <label className="relative w-full sm:w-64">
            <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-ink-faint" />
            <input
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => event.key === 'Enter' && query.trim() && visibleTools[0] && navigate(visibleTools[0].to)}
              aria-label="Search applications"
              placeholder="Search applications"
              className="field-control w-full pl-10"
            />
          </label>
          {COMPANY_FILTERS.map((filter) => (
            <button
              key={filter.value}
              type="button"
              aria-label={filter.label}
              aria-pressed={companyFilter === filter.value}
              onClick={() => setCompanyFilter(filter.value)}
              className={cn(
                'min-h-11 rounded-full border px-3 py-2 text-sm font-semibold transition max-sm:flex-1',
                companyFilter === filter.value
                  ? 'border-accent-soft-2 bg-accent-soft text-accent-soft-ink'
                  : 'border-border bg-surface text-ink-dim hover:border-accent/50 hover:text-ink',
              )}
            >
              <span className="sm:hidden">{filter.value}</span>
              <span className="hidden sm:inline">{filter.label}</span>
            </button>
          ))}
        </div>
      </div>

      {recent.length > 0 && !query && (
        <nav aria-label="Recently opened" className="mt-4 flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-ink-faint">
            <History aria-hidden="true" className="h-3.5 w-3.5" /> Recently opened
          </span>
          {recent.map((tool) => (
            <Link
              key={tool.to}
              to={tool.to}
              onPointerEnter={() => preloadPage(tool.to)}
              className="inline-flex items-center gap-2 rounded-full border border-border bg-surface px-3 py-1.5 text-xs font-semibold text-ink-dim transition hover:-translate-y-0.5 hover:border-accent/50 hover:text-ink"
            >
              <tool.icon aria-hidden="true" className="h-3.5 w-3.5 text-accent" />
              {tool.title}
            </Link>
          ))}
        </nav>
      )}

      <RevealGroup key={companyFilter} className="dashboard-tools-grid mt-5">
        {visibleTools.map((tool, index) => (
          <Reveal key={tool.to}>
            <Link
              to={tool.to}
              onPointerEnter={() => preloadPage(tool.to)}
              onFocus={() => preloadPage(tool.to)}
              onPointerMove={followPointer}
              onPointerLeave={releasePointer}
              className="group block h-full rounded-[1.25rem] focus-visible:outline-none"
            >
            <article
              className={cn(
                'tool-card h-full',
                index % 4 === 0 && 'tool-card--featured',
                index % 4 === 3 && 'tool-card--tinted',
              )}
            >
              <span className="tool-card-glow" aria-hidden="true" />
              <div className="relative flex w-full flex-col">
                <div className="flex items-center gap-3">
                  <span className="tool-card-icon grid h-12 w-12 place-items-center rounded-xl bg-accent/10 text-accent">
                    <tool.icon className="h-5 w-5" strokeWidth={1.9} />
                  </span>
                  <p className="tool-card-category text-sm font-medium text-accent">{tool.category}</p>
                </div>
                <div className="mt-2 flex-1">
                  <h3 className="tool-card-title mt-2 max-w-xl font-display text-xl font-semibold tracking-[-0.015em] text-ink">{tool.title}</h3>
                  <p className="tool-card-description mt-2 max-w-md text-sm leading-6 text-ink-dim">{tool.description}</p>
                </div>
                <span className="tool-card-action mt-5 inline-flex w-fit items-center gap-2 text-sm font-semibold text-accent">
                  Open application <ArrowRight className="h-4 w-4" />
                </span>
              </div>
            </article>
            </Link>
          </Reveal>
        ))}
      </RevealGroup>
      {visibleTools.length === 0 && accessibleTools.length > 0 && (
        <div className="glass mt-8 rounded-2xl p-8 text-center">
          <h2 className="font-display text-lg font-semibold text-ink">{query ? `Nothing matches “${query}”` : 'No applications in this filter'}</h2>
          <p className="mt-1 text-sm text-ink-dim">Try “All Applications”, or pick a different company filter above.</p>
        </div>
      )}
      {accessibleTools.length === 0 && (
        <div className="glass mt-8 rounded-2xl p-8 text-center">
          <h2 className="font-display text-lg font-semibold text-ink">No applications assigned</h2>
          <p className="mt-1 text-sm text-ink-dim">Ask an administrator to grant access to an application.</p>
        </div>
      )}
    </AppShell>
  )
}
