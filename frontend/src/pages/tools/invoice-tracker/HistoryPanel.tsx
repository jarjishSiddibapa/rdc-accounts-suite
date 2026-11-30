import { Fragment, useEffect, useState } from 'react'
import { ChevronDown, ChevronUp } from 'lucide-react'
import { GlassCard } from '@/components/GlassCard'
import { Pagination } from '@/components/Pagination'
import { get } from '@/lib/api'
import { formatIndianDateTime, formatIndianNumber } from '@/lib/regional'
import { BASE, Badge, Flash, errorText, type CheckResult, type Page, type TrackerResultRow } from './shared'

interface CheckRow extends CheckResult {
  id: number
  trigger: string
  status: string
  error_message: string | null
  checked_at: string
  duration_seconds: number | null
}

interface NotificationRow {
  id: number
  subject: string
  status: string
  error_message: string | null
  created_at: string
  sent_at: string | null
}

/** One page of a server list; a slower, older answer never replaces a newer one. */
function usePagedList<T>(path: string, refreshKey: unknown, isAdmin: boolean) {
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)
  const [data, setData] = useState<Page<T> | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let stale = false
    get<Page<T>>(`${BASE}/${path}?limit=${pageSize}&offset=${(page - 1) * pageSize}`)
      .then((next) => { if (!stale) { setData(next); setError(null) } })
      .catch((failure) => { if (!stale) setError(errorText(failure, isAdmin)) })
    return () => { stale = true }
  }, [path, page, pageSize, refreshKey, isAdmin])

  const total = data?.total ?? 0
  const pagination = {
    page,
    pageSize,
    totalItems: total,
    pageCount: Math.max(1, Math.ceil(total / pageSize)),
    onPageChange: setPage,
    onPageSizeChange: (size: number) => { setPageSize(size); setPage(1) },
  }
  return { items: data?.items ?? [], loading: !data && !error, error, pagination }
}

function breakdown(rows: TrackerResultRow[] | undefined) {
  if (!rows?.some((row) => row.pending_for_approval != null || row.submitted_to_accounts != null)) return null
  const sum = (pick: (row: TrackerResultRow) => number | undefined) => formatIndianNumber(rows.reduce((total, row) => total + (pick(row) ?? 0), 0))
  return `${sum((row) => row.pending_for_approval)} pending for approval · ${sum((row) => row.submitted_to_accounts)} submitted to accounts · ${sum((row) => row.locked)} locked`
}

export function HistoryPanel({ isAdmin, refreshKey }: { isAdmin: boolean; refreshKey: unknown }) {
  const checks = usePagedList<CheckRow>('checks', refreshKey, isAdmin)
  const mails = usePagedList<NotificationRow>('notifications', refreshKey, isAdmin)
  const [expanded, setExpanded] = useState<number | null>(null)

  return (
    <div className="flex flex-col gap-6">
      <GlassCard padding="lg" className="flex flex-col gap-4">
        <h2 className="font-display text-xl font-semibold text-ink">Checks</h2>
        {checks.error && <Flash message={{ ok: false, text: checks.error }} />}
        <div className="table-shell">
          <table className="w-full min-w-[44rem] text-left text-sm">
            <thead><tr className="border-b border-border text-xs text-ink-faint"><th className="px-3 py-3">Checked at (IST)</th><th className="px-3 py-3">Trigger</th><th className="px-3 py-3">Status</th><th className="px-3 py-3 text-right">Total pending</th><th className="px-3 py-3">Details</th></tr></thead>
            <tbody>
              {checks.items.map((row) => {
                const open = expanded === row.id
                return (
                  <Fragment key={row.id}>
                    <tr className="border-b border-border/60 align-top">
                      <td className="whitespace-nowrap px-3 py-3 text-ink-dim">{formatIndianDateTime(row.checked_at)}</td>
                      <td className="px-3 py-3 capitalize text-ink-dim">{row.trigger}</td>
                      <td className="px-3 py-3"><Badge status={row.status} /></td>
                      <td className="px-3 py-3 text-right font-semibold tabular-nums text-ink">{row.total_pending == null ? '—' : formatIndianNumber(row.total_pending)}</td>
                      <td className="px-3 py-3">
                        {row.rows?.length
                          ? <button type="button" aria-expanded={open} className="inline-flex min-h-9 items-center gap-1 text-xs font-semibold text-accent" onClick={() => setExpanded(open ? null : row.id)}>{open ? <ChevronUp className="h-4 w-4" /> : <ChevronDown className="h-4 w-4" />}Per-location results</button>
                          : <span className="block max-w-md whitespace-pre-wrap break-words text-xs text-ink-dim">{row.error_message || 'No detail available.'}</span>}
                      </td>
                    </tr>
                    {open && row.rows?.length ? (
                      <tr className="border-b border-border">
                        <td colSpan={5} className="bg-bg-soft/45 p-4">
                          <p className="mb-3 text-xs text-ink-dim">
                            {breakdown(row.rows)}
                            {isAdmin && row.total_records_scanned != null && ` · ${formatIndianNumber(row.total_records_scanned)} records on ${formatIndianNumber(row.total_pages_scanned ?? 0)} pages checked`}
                          </p>
                          <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
                            {row.rows.map((detail) => (
                              <div key={`${row.id}-${detail.location}`} className="rounded-xl border border-border bg-surface p-3">
                                <div className="flex justify-between gap-3"><div><p className="font-semibold text-ink">{detail.location}</p><p className="mt-1 text-xs text-ink-faint">{detail.responsible_person}</p></div><span className="font-display text-xl font-semibold text-accent">{detail.pending}</span></div>
                                <p className="mt-2 text-xs text-ink-dim">{detail.pending_for_approval == null ? '—' : formatIndianNumber(detail.pending_for_approval)} pending for approval · {detail.submitted_to_accounts == null ? '—' : formatIndianNumber(detail.submitted_to_accounts)} submitted to accounts</p>
                                {detail.locked != null && detail.locked > 0 && <p className="mt-1 text-xs text-ink-faint">{formatIndianNumber(detail.locked)} locked (excluded)</p>}
                                {isAdmin && <p className="mt-1 text-xs text-ink-faint">{detail.records_scanned} records · {detail.pages_scanned} pages checked</p>}
                              </div>
                            ))}
                          </div>
                        </td>
                      </tr>
                    ) : null}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
          {checks.items.length === 0 && <p className="py-8 text-center text-sm text-ink-faint">{checks.loading ? 'Loading…' : 'No tracker checks have run yet.'}</p>}
        </div>
        <Pagination itemLabel="checks" {...checks.pagination} />
      </GlassCard>

      <GlassCard padding="lg" className="flex flex-col gap-4">
        <h2 className="font-display text-xl font-semibold text-ink">Mails</h2>
        {mails.error && <Flash message={{ ok: false, text: mails.error }} />}
        <div className="table-shell">
          <table className="w-full min-w-[44rem] text-left text-sm">
            <thead><tr className="border-b border-border text-xs text-ink-faint"><th className="px-3 py-3">Created at (IST)</th><th className="px-3 py-3">Subject</th><th className="px-3 py-3">Status</th><th className="px-3 py-3">Details</th></tr></thead>
            <tbody>
              {mails.items.map((row) => (
                <tr key={row.id} className="border-b border-border/60 align-top">
                  <td className="whitespace-nowrap px-3 py-3 text-ink-dim">{formatIndianDateTime(row.created_at)}</td>
                  <td className="max-w-sm break-words px-3 py-3 text-ink">{row.subject}</td>
                  <td className="px-3 py-3"><Badge status={row.status} /></td>
                  <td className="max-w-md whitespace-pre-wrap break-words px-3 py-3 text-xs text-ink-dim">{row.error_message || (row.sent_at ? `Sent ${formatIndianDateTime(row.sent_at)}` : 'Awaiting delivery')}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {mails.items.length === 0 && <p className="py-8 text-center text-sm text-ink-faint">{mails.loading ? 'Loading…' : 'No tracker mails yet.'}</p>}
        </div>
        <Pagination itemLabel="mails" {...mails.pagination} />
      </GlassCard>
    </div>
  )
}
