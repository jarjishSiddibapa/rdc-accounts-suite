import { useCallback, useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, ChevronDown, Trash2, Upload } from 'lucide-react'
import { del, get, postForm } from '@/lib/api'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import { message } from '../hsbc/parts'
import type { Bank, Coverage, CoverageReply, StatementUpload, UploadReply } from './types'

const BASE = '/tools/bank-reco'
const ACCEPT = '.xlsx,.xlsm,.xlsb,.xls,.csv,.txt,.htm,.html'
const ISO = /^\d{4}-\d{2}-\d{2}$/

const money = (v: number | null | undefined) =>
  v === null || v === undefined ? '' : formatIndianNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const day = (v: string | null | undefined) => (v ? formatIndianDate(v) : '')

interface Outcome { upload?: UploadReply; error?: string; busy?: boolean }

/**
 * Bank statements are kept: upload one whenever you have it (it need not be for a report you are about to run) and
 * every report of its period uses the lines. Shows, per bank, what is stored and what falls in this report's period.
 */
export function Statements({ banks, inRun, cutoff, fromDate, isAdmin, busy, onCoverage }: {
  banks: Bank[]; inRun: Set<number>; cutoff: string; fromDate: string; isAdmin: boolean; busy: boolean
  onCoverage: (linesInPeriod: Record<string, number>) => void
}) {
  const [cov, setCov] = useState<CoverageReply | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [outcome, setOutcome] = useState<Record<number, Outcome>>({})
  const [open, setOpen] = useState<number | null>(null)
  const [history, setHistory] = useState<StatementUpload[] | null>(null)

  const reload = useCallback(() => {
    const q = new URLSearchParams()
    if (ISO.test(cutoff)) q.set('cutoff', cutoff)
    if (ISO.test(fromDate)) q.set('from_date', fromDate)
    get<CoverageReply>(`${BASE}/statements/coverage?${q.toString()}`)
      .then((r) => {
        setCov(r)
        setLoadError(null)
        onCoverage(Object.fromEntries(Object.entries(r.period).map(([id, c]) => [id, c.lines])))
      })
      .catch((err) => setLoadError(message(err, 'The stored statements could not be loaded.')))
  }, [cutoff, fromDate, onCoverage])
  useEffect(() => { reload() }, [reload])

  async function upload(b: Bank, file: File) {
    setOutcome((o) => ({ ...o, [b.id]: { busy: true } }))
    try {
      const form = new FormData()
      form.append('file', file)
      const r = await postForm<UploadReply>(`${BASE}/banks/${b.id}/statements`, form)
      setOutcome((o) => ({ ...o, [b.id]: { upload: r } }))
      reload()
      if (open === b.id) void showHistory(b.id)
    } catch (err) {
      setOutcome((o) => ({ ...o, [b.id]: { error: message(err, 'This statement could not be read.') } }))
    }
  }

  async function showHistory(id: number) {
    setHistory(null)
    try {
      const r = await get<{ uploads: StatementUpload[] }>(`${BASE}/banks/${id}/statements`)
      setHistory(r.uploads)
    } catch (err) {
      setHistory([])
      setLoadError(message(err, 'The uploads could not be loaded.'))
    }
  }

  async function toggle(id: number) {
    if (open === id) { setOpen(null); return }
    setOpen(id)
    await showHistory(id)
  }

  async function forget(u: StatementUpload) {
    if (!window.confirm(`Forget the upload "${u.filename}" and the ${formatIndianNumber(u.added_lines)} lines it added? This cannot be undone.`)) return
    try {
      await del(`${BASE}/statements/${u.id}`)
      reload()
      await showHistory(u.bank_id)
    } catch (err) {
      setLoadError(message(err, 'The upload could not be removed.'))
    }
  }

  return (
    <div className="flex flex-col gap-3">
      {loadError && <p className="text-sm text-red-600 dark:text-red-400" role="alert">{loadError}</p>}
      <ul className="flex flex-col gap-3">
        {banks.map((b) => {
          const total: Coverage | undefined = cov?.total[String(b.id)]
          const period: Coverage | undefined = cov?.period[String(b.id)]
          const o = outcome[b.id]
          const included = inRun.has(b.id)
          return (
            <li key={b.id} className={`subpanel flex flex-col gap-2 p-3 ${included ? '' : 'opacity-70'}`} data-testid={`statement-row-${b.id}`}>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <p className="text-sm font-semibold text-ink">{b.name}{!included && <span className="ml-2 text-xs font-normal text-ink-faint">not in this run</span>}</p>
                  <p className="text-xs text-ink-faint">{b.layout_name}{b.gl_code ? ` · GL ${b.gl_code}` : ' · not linked to an ERP account'}</p>
                </div>
                <div className="flex items-center gap-2">
                  {total && (
                    <button type="button" className="inline-flex min-h-9 items-center gap-1 rounded-lg px-2 text-xs font-semibold text-accent hover:underline"
                      aria-expanded={open === b.id} aria-label={`Uploads of ${b.name}`} onClick={() => void toggle(b.id)}>
                      Uploads <ChevronDown className={`h-3.5 w-3.5 transition-transform ${open === b.id ? 'rotate-180' : ''}`} />
                    </button>
                  )}
                  <label className={`inline-flex min-h-10 cursor-pointer items-center gap-2 rounded-xl border border-border bg-surface px-3 text-sm font-semibold text-ink hover:border-accent/40 hover:text-accent ${busy || o?.busy ? 'pointer-events-none opacity-50' : ''}`}>
                    <Upload className="h-4 w-4" />
                    {o?.busy ? 'Reading…' : total ? 'Add a statement' : 'Upload statement'}
                    <input type="file" accept={ACCEPT} className="sr-only" aria-label={`${b.name} bank statement`} disabled={busy || o?.busy}
                      onChange={(e) => {
                        const f = e.target.files?.[0]
                        e.target.value = ''
                        if (f) void upload(b, f)
                      }} />
                  </label>
                </div>
              </div>

              <div className="text-xs leading-5" role="status">
                {!total && !o && <p className="text-ink-faint">No statement stored yet. Without one this bank gets only its ERP side.</p>}
                {total && (
                  <p className="text-ink-dim">
                    Stored: {day(total.first)} to {day(total.last)}, {formatIndianNumber(total.lines)} lines from {formatIndianNumber(total.uploads)} upload{total.uploads === 1 ? '' : 's'}.
                  </p>
                )}
                {total && included && (period
                  ? (
                    <p className="text-ink-dim">
                      For this report: {formatIndianNumber(period.lines)} lines, {day(period.first)} to {day(period.last)}; closing {money(period.closing)} on {day(period.last)}.
                      {ISO.test(cutoff) && period.last < cutoff && ` The stored lines end before the cut-off ${day(cutoff)}: upload the later statement for a closing balance of the cut-off.`}
                    </p>
                  )
                  : <p className="text-amber-700 dark:text-amber-400">No stored line falls in this report's period, so this bank gets only its ERP side.</p>)}
                {period && period.gap_count > 0 && included && (
                  <div className="text-amber-700 dark:text-amber-400">
                    <p className="flex items-center gap-1"><AlertTriangle className="h-3.5 w-3.5" /> Lines may be missing ({formatIndianNumber(period.gap_count)} place{period.gap_count === 1 ? '' : 's'}): the running balance does not follow.</p>
                    <ul className="ml-5 list-disc">
                      {period.gaps.map((g) => <li key={g.from + g.to}>between {day(g.from)} and {day(g.to)} (balance off by {money(g.difference)})</li>)}
                    </ul>
                  </div>
                )}
                {o?.error && <p className="text-red-600 dark:text-red-400">{o.error}</p>}
                {o?.upload && (
                  <div className="mt-1">
                    <p className="flex items-center gap-1 text-emerald-600 dark:text-emerald-400">
                      <CheckCircle2 className="h-3.5 w-3.5" />
                      {o.upload.upload.filename}: {formatIndianNumber(o.upload.upload.lines)} lines read, {day(o.upload.upload.first)} to {day(o.upload.upload.last)}: {formatIndianNumber(o.upload.upload.added_lines)} new line{o.upload.upload.added_lines === 1 ? '' : 's'} kept
                      {o.upload.upload.already_stored_lines > 0 && `, ${formatIndianNumber(o.upload.upload.already_stored_lines)} already stored`}.
                    </p>
                    <p className="text-ink-dim">
                      Opening {money(o.upload.upload.opening)}, credits {money(o.upload.upload.credits)}, debits {money(o.upload.upload.debits)}, closing {money(o.upload.upload.closing)}.
                    </p>
                    {o.upload.upload.proves
                      ? <p className="text-emerald-600 dark:text-emerald-400">Opening + credits − debits = closing: this statement is complete.</p>
                      : <p className="text-amber-700 dark:text-amber-400">Opening + credits − debits differs from the closing by {money(o.upload.upload.proof_difference)}: some lines may be missing from the file.</p>}
                    {o.upload.upload.warnings.map((w) => <p key={w} className="text-amber-700 dark:text-amber-400">{w}</p>)}
                  </div>
                )}
              </div>

              {open === b.id && (
                <div className="rounded-lg border border-border p-2 text-xs" data-testid={`uploads-${b.id}`}>
                  {history === null ? <p className="text-ink-faint">Loading…</p> : history.length === 0 ? <p className="text-ink-faint">No uploads.</p> : (
                    <ul className="flex flex-col gap-1.5">
                      {history.map((u) => (
                        <li key={u.id} className="flex flex-wrap items-center justify-between gap-2">
                          <span className="min-w-0 text-ink-dim">
                            <span className="font-semibold text-ink">{u.filename}</span> · {day(u.first)} to {day(u.last)} · {formatIndianNumber(u.lines)} lines
                            {` (${formatIndianNumber(u.added_lines)} new${u.already_stored_lines > 0 ? `, ${formatIndianNumber(u.already_stored_lines)} already stored` : ''})`}
                            {!u.proves && ' · did not prove out'} · uploaded {formatIndianDate(u.uploaded_at.slice(0, 10))}
                          </span>
                          {isAdmin && (
                            <button type="button" className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-red-600 hover:bg-bg-soft dark:text-red-400"
                              aria-label={`Forget the upload ${u.filename}`} onClick={() => void forget(u)}>
                              <Trash2 className="h-3.5 w-3.5" /> Forget
                            </button>
                          )}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </li>
          )
        })}
      </ul>
    </div>
  )
}
