import { useEffect, useRef, useState } from 'react'
import { Modal } from '@/components/Modal'
import { Pagination } from '@/components/Pagination'
import { SearchBox } from '@/components/SearchBox'
import { get } from '@/lib/api'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import { message } from '../hsbc/parts'
import type { Bank, StatementUpload, StoredLinesReply } from './types'

const BASE = '/tools/bank-reco'
const ISO = /^\d{4}-\d{2}-\d{2}$/

const money = (v: number | null | undefined) =>
  v === null || v === undefined || v === 0
    ? ''
    : formatIndianNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

/**
 * The stored lines of a bank: all of them, or the lines one upload added. Searchable (narration / reference), limited to
 * a date range when asked, one page at a time (the bank can hold many thousands of lines).
 */
export function StatementLinesModal({ bank, upload, onClose }: { bank: Bank; upload: StatementUpload | null; onClose: () => void }) {
  const [text, setText] = useState('')
  const [search, setSearch] = useState('')
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(50)
  const [data, setData] = useState<StoredLinesReply | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const seq = useRef(0)

  // the search runs when typing pauses, not on every key
  useEffect(() => {
    const t = window.setTimeout(() => { setSearch(text); setPage(1) }, 300)
    return () => window.clearTimeout(t)
  }, [text])

  useEffect(() => {
    const mine = ++seq.current
    const q = new URLSearchParams({ offset: String((page - 1) * pageSize), limit: String(pageSize) })
    if (upload) q.set('upload_id', String(upload.id))
    if (ISO.test(from)) q.set('from_date', from)
    if (ISO.test(to)) q.set('to_date', to)
    if (search.trim()) q.set('q', search.trim())
    setLoading(true)
    get<StoredLinesReply>(`${BASE}/banks/${bank.id}/statement-lines?${q.toString()}`)
      .then((r) => { if (mine === seq.current) { setData(r); setError(null) } })
      .catch((err) => { if (mine === seq.current) setError(message(err, 'The lines could not be loaded.')) })
      .finally(() => { if (mine === seq.current) setLoading(false) })
  }, [bank.id, upload, from, to, search, page, pageSize])

  const total = data?.total ?? 0
  const pageCount = Math.max(1, Math.ceil(total / pageSize))
  const title = upload ? `${bank.name}: ${upload.filename}` : `${bank.name}: all stored lines`

  return (
    <Modal open onClose={onClose} title={title} className="sm:max-w-6xl">
      <div className="flex flex-col gap-3" data-testid="statement-lines">
        {upload && (
          <p className="text-xs leading-5 text-ink-dim">
            The {formatIndianNumber(upload.added_lines)} line{upload.added_lines === 1 ? '' : 's'} this upload added
            {upload.already_stored_lines > 0 && ` (the other ${formatIndianNumber(upload.already_stored_lines)} of its ${formatIndianNumber(upload.lines)} were already stored from earlier uploads)`}.
            {' '}Uploaded {formatIndianDate(upload.uploaded_at.slice(0, 10))}{upload.uploaded_by_name ? ` by ${upload.uploaded_by_name}` : ''}.
          </p>
        )}
        <div className="flex flex-wrap items-end gap-3">
          <SearchBox value={text} onChange={setText} placeholder="Search narration or reference…" aria-label="Search the lines" className="min-w-56 flex-1" />
          <label className="flex flex-col gap-1 text-xs font-semibold text-ink-dim">From
            <input type="date" className="field-control" value={from} onChange={(e) => { setFrom(e.target.value); setPage(1) }} aria-label="Lines from date" />
          </label>
          <label className="flex flex-col gap-1 text-xs font-semibold text-ink-dim">To
            <input type="date" className="field-control" value={to} onChange={(e) => { setTo(e.target.value); setPage(1) }} aria-label="Lines to date" />
          </label>
        </div>

        {error && <p className="text-sm text-red-600 dark:text-red-400" role="alert">{error}</p>}
        {data && (
          <p className="text-xs text-ink-dim" role="status">
            {formatIndianNumber(total)} line{total === 1 ? '' : 's'}{search.trim() || from || to ? ' match' : ''}: credits {money(data.credits) || '0.00'}, debits {money(data.debits) || '0.00'}.
          </p>
        )}

        <div className="max-h-[55dvh] overflow-auto rounded-lg border border-border">
          <table className="w-full min-w-[720px] text-left text-xs">
            <thead className="sticky top-0 bg-surface text-ink-dim">
              <tr>
                <th className="px-2 py-2 font-semibold">Date</th>
                <th className="px-2 py-2 font-semibold">Narration</th>
                <th className="px-2 py-2 font-semibold">Reference</th>
                <th className="px-2 py-2 text-right font-semibold">Debit</th>
                <th className="px-2 py-2 text-right font-semibold">Credit</th>
                <th className="px-2 py-2 text-right font-semibold">Balance</th>
                {!upload && <th className="px-2 py-2 font-semibold">From upload</th>}
              </tr>
            </thead>
            <tbody>
              {data?.lines.map((l) => (
                <tr key={l.id} className="border-t border-border align-top">
                  <td className="whitespace-nowrap px-2 py-1.5">{formatIndianDate(l.date)}{l.time ? ` ${l.time}` : ''}</td>
                  <td className="px-2 py-1.5 break-words">{l.narration}</td>
                  <td className="px-2 py-1.5 break-words">{l.reference}</td>
                  <td className="whitespace-nowrap px-2 py-1.5 text-right tabular-nums">{money(l.debit)}</td>
                  <td className="whitespace-nowrap px-2 py-1.5 text-right tabular-nums">{money(l.credit)}</td>
                  <td className="whitespace-nowrap px-2 py-1.5 text-right tabular-nums">{money(l.balance)}</td>
                  {!upload && <td className="px-2 py-1.5 text-ink-faint">{l.file}</td>}
                </tr>
              ))}
              {data && data.lines.length === 0 && (
                <tr><td colSpan={upload ? 6 : 7} className="px-2 py-6 text-center text-ink-faint">No lines{search.trim() || from || to ? ' match.' : '.'}</td></tr>
              )}
              {!data && loading && (
                <tr><td colSpan={upload ? 6 : 7} className="px-2 py-6 text-center text-ink-faint">Loading…</td></tr>
              )}
            </tbody>
          </table>
        </div>

        <Pagination page={page} pageCount={pageCount} pageSize={pageSize} totalItems={total}
          itemLabel={total === 1 ? 'line' : 'lines'} pageSizeOptions={[25, 50, 100, 250]}
          onPageChange={setPage} onPageSizeChange={(n) => { setPageSize(n); setPage(1) }} />
      </div>
    </Modal>
  )
}
