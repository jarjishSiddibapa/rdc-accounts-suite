import { useEffect, useRef, useState } from 'react'
import { Download, Maximize2 } from 'lucide-react'
import { Button } from '@/components/Button'
import { Modal } from '@/components/Modal'
import { ApiError, get } from '@/lib/api'

// an A4 sheet in screen pixels: the statement is landscape (297 x 210 mm), the confirmation letter portrait
const A4_LONG = 1122.5
const A4_SHORT = 793.7

interface Props {
  /** API path of the statement's page view, without the `full` flag. */
  path: string
  name: string
  /** How many single-customer statements go with this one (0 when it goes alone). */
  others: number
  downloading: boolean
  onDownload: () => void
  /** The PDF is the balance confirmation letter, not the statement. */
  letter?: boolean
}

function usePage(url: string | null) {
  const [page, setPage] = useState<{ url: string; html?: string; error?: string } | null>(null)
  useEffect(() => {
    if (!url) return
    let stale = false
    get<{ html: string }>(url)
      .then((data) => { if (!stale) setPage({ url, html: data.html }) })
      .catch((err) => { if (!stale) setPage({ url, error: err instanceof ApiError ? err.message : 'Could not show the statement.' }) })
    return () => { stale = true }
  }, [url])
  return page && page.url === url ? page : null
}

/** A sheet-wide frame shrunk to whatever width it is given. */
function Sheet({ html, title, height, scroll, portrait }: { html: string; title: string; height?: string; scroll?: boolean; portrait?: boolean }) {
  const sheetWidth = portrait ? A4_SHORT : A4_LONG
  const sheetHeight = portrait ? A4_LONG : A4_SHORT
  const holder = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState({ width: 0, height: 0 })
  useEffect(() => {
    const element = holder.current
    if (!element) return
    const watch = new ResizeObserver(() => setSize({ width: element.clientWidth, height: element.clientHeight }))
    watch.observe(element)
    return () => watch.disconnect()
  }, [])
  const scale = size.width / sheetWidth
  return (
    <div ref={holder} className="w-full overflow-hidden bg-white" style={{ height: height ?? size.width * (sheetHeight / sheetWidth) }}>
      {scale > 0 && (
        <iframe title={title} sandbox="" srcDoc={html} tabIndex={scroll ? 0 : -1} scrolling={scroll ? 'auto' : 'no'}
          className="origin-top-left border-0 bg-white"
          style={{ width: sheetWidth, height: scroll ? size.height / scale : sheetHeight, transform: `scale(${scale})`, pointerEvents: scroll ? undefined : 'none' }} />
      )}
    </div>
  )
}

/** The first page of a reminder's PDF, small, beside its addresses. A click opens the whole statement. */
export function StatementPage({ path, name, others, downloading, onDownload, letter }: Props) {
  const what = letter ? 'confirmation letter' : 'statement'
  const [open, setOpen] = useState(false)
  const first = usePage(path)
  const whole = usePage(open ? `${path}?full=true` : null)
  return (
    <div className="mx-auto flex w-full max-w-[360px] flex-col gap-1.5">
      <p className="text-xs font-semibold text-ink">The PDF that goes with the mail</p>
      <button type="button" onClick={() => setOpen(true)} disabled={!first?.html} aria-label={`Open the ${what} of ${name}`}
        className="group relative block overflow-hidden rounded-xl border border-border bg-white shadow-md transition hover:shadow-xl">
        {first?.html ? (
          <Sheet html={first.html} title={`First page of the ${what} of ${name}`} portrait={letter} />
        ) : (
          <span className={`${letter ? 'aspect-[210/297]' : 'aspect-[297/210]'} grid w-full place-items-center px-4 text-xs text-slate-500`}>
            {first?.error ?? 'Laying out the first page...'}
          </span>
        )}
        {first?.html && (
          <span className="absolute bottom-2 right-2 flex items-center gap-1 rounded-full bg-slate-900/75 px-2.5 py-1 text-[11px] font-semibold text-white opacity-90 group-hover:opacity-100">
            <Maximize2 className="h-3 w-3" /> See it all
          </span>
        )}
      </button>
      <p className="text-xs text-ink-faint">
        {others > 0 ? `This group statement, plus ${others} single-customer statements (left out if the mail gets too big).` : `Page 1 of the ${what}.`}
      </p>

      <Modal open={open} onClose={() => setOpen(false)} title={`${letter ? 'Confirmation letter' : 'Statement'} of ${name}`} className={letter ? 'max-w-3xl' : 'max-w-5xl'}>
        <div className="flex flex-col gap-3">
          <div className="overflow-hidden rounded-xl border border-border bg-white">
            {whole?.html ? (
              <Sheet html={whole.html} title={`Full ${what} of ${name}`} height="62vh" scroll portrait={letter} />
            ) : (
              <p className="grid h-[62vh] place-items-center text-sm text-slate-500">{whole?.error ?? `Laying out the ${what}...`}</p>
            )}
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs text-ink-faint">{letter ? 'The PDF has one A4 page for each customer.' : 'Shown as one long page. The PDF splits it into numbered A4 landscape pages.'}</span>
            <Button variant="secondary" icon={<Download className="h-4 w-4" />} disabled={downloading}
              onClick={() => { setOpen(false); onDownload() }}>Download the PDF</Button>
          </div>
        </div>
      </Modal>
    </div>
  )
}
