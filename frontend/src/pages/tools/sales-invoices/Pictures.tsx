import { useRef, useState } from 'react'
import { CheckCircle2, ImagePlus } from 'lucide-react'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { GlassCard } from '@/components/GlassCard'
import { postForm } from '@/lib/api'
import { BASE, type Status } from '@/lib/salesInvoices'
import { message } from '../hsbc/parts'

/** The pictures printed on the invoice (logo, seal, signature, certification logos). They are never kept in Git: an
 *  administrator reads them once out of the invoice template file of the desktop app. */
export function Pictures({ status, onDone }: { status: Status; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)
  const input = useRef<HTMLInputElement>(null)
  const pictures = Object.values(status.assets)
  const ready = status.assets_ready

  if (!status.is_admin) {
    return ready ? null : (
      <p className="status-banner border-amber-500/30 bg-amber-500/8 text-amber-600 dark:text-amber-400">
        An administrator has to set up the invoice pictures (logo, seal, signature) here once before invoices can be made.
      </p>
    )
  }

  async function upload(file: File | undefined) {
    if (!file) return
    setBusy(true)
    setError(null)
    setDone(null)
    try {
      const form = new FormData()
      form.append('file', file)
      const result = await postForm<{ stored: string[] }>(`${BASE}/assets/import`, form)
      setDone(`${result.stored.length} pictures read from “${file.name}”.`)
      onDone()
    } catch (err) {
      setError(message(err, 'The pictures could not be read from this file.'))
    } finally {
      setBusy(false)
      if (input.current) input.current.value = ''
    }
  }

  const [open, setOpen] = useState(false)
  if (ready && !open && !done && !error) {
    // Everything is in place: nobody needs to see this. Administrators keep one quiet line to read the pictures again.
    return (
      <p className="text-xs text-ink-faint">
        Invoice pictures are set up.{' '}
        <button type="button" className="font-medium text-accent hover:underline" onClick={() => setOpen(true)}>Change them</button>
      </p>
    )
  }

  return (
    <GlassCard padding="lg" className="flex flex-col gap-3">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div className="min-w-0">
          <h3 className="font-display text-base font-semibold text-ink">
            Invoice pictures {ready && <span className="ml-2 inline-flex items-center gap-1 text-sm font-medium text-emerald-500"><CheckCircle2 className="h-4 w-4" />ready</span>}
          </h3>
          <p className="mt-1 text-sm text-ink-dim">
            The logo, company seal, signature and certification logos are not part of the program (the seal and signature must
            not be in Git). Read them once from the invoice template file of the desktop app
            (<span className="font-mono text-xs">RDCPGSTBATCHREPRINT…rtf.doc</span>). The same file is kept for the
            “Microsoft Word” way of making the pages, which fills it just as the desktop app does.
          </p>
        </div>
        <input ref={input} type="file" accept=".doc,.rtf" className="sr-only" aria-label="Invoice template file"
          onChange={(event) => void upload(event.target.files?.[0])} />
        <Button className="shrink-0 self-start" variant={ready ? 'secondary' : 'primary'} icon={<ImagePlus className="h-4 w-4" />} loading={busy}
          onClick={() => input.current?.click()}>
          {ready ? 'Read the pictures again' : 'Read the template'}
        </Button>
      </div>
      <details open={!ready}>
        <summary className="cursor-pointer text-xs font-semibold text-ink-dim">The pictures ({pictures.filter((p) => p.present).length} of {pictures.length} read)</summary>
        <ul className="mt-2 grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
          {pictures.map((p) => (
            <li key={p.label} className="flex items-center gap-2">
              <span className={p.present ? 'text-emerald-500' : p.required ? 'text-red-500' : 'text-ink-faint'}>
                {p.present ? '✓' : p.required ? '✗' : '–'}
              </span>
              <span className={p.present ? 'text-ink' : 'text-ink-dim'}>{p.label}{!p.required && !p.present ? ' (optional)' : ''}</span>
            </li>
          ))}
        </ul>
      </details>
      {done && <p className="text-sm text-emerald-500">{done}</p>}
      {error && <ErrorBanner>{error}</ErrorBanner>}
    </GlassCard>
  )
}
