import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { X } from 'lucide-react'
import { get } from '@/lib/api'
import { BASE, type Chip, type Suggestion } from '@/lib/salesInvoices'
import { useDebouncedValue } from '@/hooks/useDebouncedValue'
import { cn } from '@/utils/cn'

/** The customer box: type a name and pick a suggestion (that customer), or press Enter to use what was typed as a
 *  name pattern (``*`` = any text). Each entry is a chip that can be removed. */
export function CustomerNames({ chips, onChange, disabled }: {
  chips: Chip[]; onChange: (chips: Chip[]) => void; disabled?: boolean
}) {
  const [text, setText] = useState('')
  const [items, setItems] = useState<Suggestion[]>([])
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)
  const typed = useDebouncedValue(text.trim(), 200)
  const listId = useId()
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (typed.length < 2) {
      setItems([])
      setFailed(false)
      return
    }
    let stale = false
    setLoading(true)
    void get<{ items: Suggestion[] }>(`${BASE}/customers/suggest?q=${encodeURIComponent(typed)}`)
      .then((r) => { if (!stale) { setItems(r.items); setFailed(false); setActive(-1) } })
      .catch(() => { if (!stale) { setItems([]); setFailed(true) } })
      .finally(() => { if (!stale) setLoading(false) })
    return () => { stale = true }
  }, [typed])

  useEffect(() => {
    const close = (event: MouseEvent) => { if (!box.current?.contains(event.target as Node)) setOpen(false) }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [])

  const has = (chip: Chip) => chips.some((c) => (c.kind === 'name' && chip.kind === 'name' ? c.text.toLowerCase() === chip.text.toLowerCase()
    : c.kind === 'customer' && chip.kind === 'customer' && c.code === chip.code))

  function add(chip: Chip) {
    if (!has(chip)) onChange([...chips, chip])
    setText('')
    setItems([])
    setActive(-1)
  }

  function onKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'ArrowDown' && items.length) { event.preventDefault(); setOpen(true); setActive((i) => (i + 1) % items.length) }
    else if (event.key === 'ArrowUp' && items.length) { event.preventDefault(); setActive((i) => (i <= 0 ? items.length - 1 : i - 1)) }
    else if (event.key === 'Escape') setOpen(false)
    else if (event.key === 'Enter' || event.key === ';') {
      event.preventDefault()
      if (active >= 0 && items[active]) add({ kind: 'customer', code: items[active].code, name: items[active].name })
      else if (text.trim()) add({ kind: 'name', text: text.trim() })
    } else if (event.key === 'Backspace' && !text && chips.length) onChange(chips.slice(0, -1))
  }

  return (
    <div ref={box} className="relative">
      <div className={cn('field-control flex min-h-11 flex-wrap items-center gap-1.5 py-1.5', disabled && 'opacity-60')}>
        {chips.map((chip, index) => (
          <span key={chip.kind === 'name' ? `n:${chip.text}` : `c:${chip.code}`}
            className="inline-flex max-w-full items-center gap-1 rounded-lg border border-border bg-bg-soft px-2 py-1 text-xs text-ink">
            <span className="truncate">
              {chip.kind === 'name' ? <>{chip.text}<span className="ml-1 text-ink-faint">(name)</span></>
                : <>{chip.name}<span className="ml-1 text-ink-faint">({chip.code})</span></>}
            </span>
            <button type="button" disabled={disabled} aria-label={`Remove ${chip.kind === 'name' ? chip.text : chip.name}`}
              className="rounded text-ink-faint hover:text-ink" onClick={() => onChange(chips.filter((_, i) => i !== index))}>
              <X className="h-3.5 w-3.5" />
            </button>
          </span>
        ))}
        <input
          type="text" role="combobox" aria-expanded={open && items.length > 0} aria-controls={listId} aria-autocomplete="list"
          autoComplete="off" disabled={disabled} value={text} maxLength={200}
          placeholder={chips.length ? '' : 'Type a customer name, e.g. acme or ABC*'}
          className="min-w-[12rem] flex-1 bg-transparent text-sm text-ink outline-none placeholder:text-ink-faint"
          onChange={(event) => { setText(event.target.value); setOpen(true) }}
          onFocus={() => setOpen(true)} onKeyDown={onKey}
        />
      </div>
      {open && text.trim().length >= 2 && (
        <ul id={listId} role="listbox"
          className="absolute z-20 mt-1 max-h-72 w-full overflow-auto rounded-xl border border-border bg-surface p-1 shadow-lg">
          {items.map((item, index) => (
            <li key={item.code} role="option" aria-selected={index === active}>
              <button type="button"
                className={cn('flex w-full items-baseline justify-between gap-3 rounded-lg px-3 py-2 text-left text-sm hover:bg-bg-soft',
                  index === active && 'bg-bg-soft', !item.active && 'text-ink-faint')}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => add({ kind: 'customer', code: item.code, name: item.name })}>
                <span className="min-w-0 truncate">{item.name}</span>
                <span className="shrink-0 text-xs text-ink-faint">{item.code}{item.active ? '' : ' · inactive'}</span>
              </button>
            </li>
          ))}
          {!items.length && (
            <li className="px-3 py-2 text-xs text-ink-faint">
              {loading ? 'Looking …' : failed ? 'Suggestions are not available now.' : 'No customer name contains this.'}
            </li>
          )}
          <li>
            <button type="button" className="w-full rounded-lg px-3 py-2 text-left text-xs text-ink-dim hover:bg-bg-soft"
              onMouseDown={(event) => event.preventDefault()} onClick={() => add({ kind: 'name', text: text.trim() })}>
              Use “{text.trim()}” as a name{/[*%?]/.test(text) ? ' pattern' : ' (every customer whose name has these words)'}
            </button>
          </li>
        </ul>
      )}
    </div>
  )
}
