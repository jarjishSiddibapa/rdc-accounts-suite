import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import { CornerDownLeft, LayoutDashboard, Search, Settings } from 'lucide-react'
import { Modal } from '@/components/Modal'
import { useAuth } from '@/lib/auth-context'
import { canOpenApp } from '@/lib/app-access'
import { preloadPage } from '@/lib/page-loaders'
import { recentTools } from '@/lib/recent-tools'
import { searchTools } from '@/lib/tool-search'
import { TOOLS_CATALOG, type ToolCatalogEntry } from '@/lib/toolsCatalog'
import { cn } from '@/utils/cn'

const OTHER_PAGES: ToolCatalogEntry[] = [
  { to: '/', title: 'Dashboard', description: 'home all applications', icon: LayoutDashboard, appKey: '', category: 'General', company: 'RDC' },
  { to: '/settings', title: 'Settings', description: 'profile password account', icon: Settings, appKey: '', category: 'General', company: 'RDC' },
]

/** Ctrl+K from anywhere: type part of a tool's name and press Enter. */
export function QuickSwitcher({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { user } = useAuth()
  const navigate = useNavigate()
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  const list = useRef<HTMLUListElement>(null)

  const results = useMemo(() => {
    if (!open) return []
    const mine = TOOLS_CATALOG.filter((tool) => canOpenApp(user, tool.appKey))
    if (query.trim()) return searchTools([...mine, ...OTHER_PAGES], query)
    const recent = user ? recentTools(user.email) : []
    const first = recent.map((path) => mine.find((tool) => tool.to === path)).filter((tool): tool is ToolCatalogEntry => !!tool)
    return [...first, ...mine.filter((tool) => !recent.includes(tool.to)), ...OTHER_PAGES]
  }, [open, query, user])

  useEffect(() => {
    if (!open) return
    setQuery('')
    setActive(0)
    // after the dialog has put its own focus on the close button
    const timer = window.setTimeout(() => input.current?.focus(), 40)
    return () => window.clearTimeout(timer)
  }, [open])

  useEffect(() => {
    list.current?.children[active]?.scrollIntoView({ block: 'nearest' })
    if (results[active]) preloadPage(results[active].to)
  }, [active, results])

  function go(path: string) {
    onClose()
    navigate(path)
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      const step = event.key === 'ArrowDown' ? 1 : -1
      setActive((index) => (results.length ? (index + step + results.length) % results.length : 0))
    } else if (event.key === 'Enter' && results[active]) {
      event.preventDefault()
      go(results[active].to)
    }
  }

  return (
    <Modal open={open} onClose={onClose} title="Find a tool" className="max-w-xl">
      <div className="relative">
        <Search aria-hidden="true" className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-ink-faint" />
        <input
          ref={input}
          value={query}
          onChange={(event) => {
            setQuery(event.target.value)
            setActive(0)
          }}
          onKeyDown={onKeyDown}
          role="combobox"
          aria-label="Search tools"
          aria-expanded="true"
          aria-controls="quick-switcher-results"
          aria-activedescendant={results[active] ? `quick-${active}` : undefined}
          placeholder="Type part of a name, e.g. bank reco"
          className="field-control w-full pl-10"
        />
      </div>
      <ul ref={list} id="quick-switcher-results" role="listbox" aria-label="Tools" className="mt-3 flex max-h-[50dvh] flex-col gap-1 overflow-y-auto">
        {results.map((tool, index) => (
          <li key={tool.to} id={`quick-${index}`} role="option" aria-selected={index === active}>
            <button
              type="button"
              tabIndex={-1}
              onClick={() => go(tool.to)}
              onPointerMove={() => setActive(index)}
              className={cn('flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left', index === active ? 'bg-accent/10' : '')}
            >
              <tool.icon aria-hidden="true" className="h-4 w-4 shrink-0 text-accent" />
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-semibold text-ink">{tool.title}</span>
                <span className="block text-xs text-ink-faint">{tool.category}</span>
              </span>
              {index === active && <CornerDownLeft aria-hidden="true" className="h-4 w-4 shrink-0 text-ink-faint" />}
            </button>
          </li>
        ))}
      </ul>
      {results.length === 0 && <p className="py-6 text-center text-sm text-ink-dim">Nothing matches “{query}”.</p>}
    </Modal>
  )
}
