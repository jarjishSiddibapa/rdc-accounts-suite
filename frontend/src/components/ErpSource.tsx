import { useEffect, useRef, useState } from 'react'
import { Database, Download } from 'lucide-react'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { REPORTING_LEVEL } from '@/components/OrganizationPicker'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { ApiError, apiUrl, get, post } from '@/lib/api'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'

export type ErpKind = 'unaccounted' | 'mrn' | 'po' | 'payables'

/** What the server reads from the ERP for one report: nothing is chosen, the server works the dates out. */
export interface ErpWindow {
  /** How far back the ERP is read, "YYYY-MM-DD"; not sent for a report that is of everything still open. */
  from?: string
  /** The day the report is of (for Pending MRN: the last receipt day it keeps; `to` is up to when bookings count). */
  as_of: string
  /** The last day the server reads up to (the PO program is given the day after). */
  to: string
}

export interface ErpOptions {
  available: boolean
  windows: Record<ErpKind, ErpWindow>
}

interface ErpFetchResult {
  files: { name: string; rows: number }[]
  empty_periods: string[]
}

interface Fetched extends ErpFetchResult {
  jobId: string
  at: Date
}

const LABELS: Record<ErpKind, string> = {
  unaccounted: 'Unaccounted Transactions',
  mrn: 'Pending MRN',
  po: 'Uninvoiced Expense PO',
  payables: 'RDC Payables Ageing',
}

/** What the server can fetch from the ERP; null when it cannot, and the page then works by upload only. */
export function useErpOptions(base: string): ErpOptions | null {
  const [options, setOptions] = useState<ErpOptions | null>(null)
  useEffect(() => {
    let live = true
    get<ErpOptions>(`${base}/erp/options`)
      .then((res) => {
        if (live && res?.available) setOptions(res)
      })
      .catch(() => {
        // Upload stays available.
      })
    return () => {
      live = false
    }
  }, [base])
  return options
}

/** What each report is of (see the server's erp_window). Known even where the ERP is not set up, because the mail's
 *  month labels and file names follow it. Null until the server has answered. */
export function useReportDates(base: string): Record<ErpKind, ErpWindow> | null {
  const [windows, setWindows] = useState<Record<ErpKind, ErpWindow> | null>(null)
  useEffect(() => {
    let live = true
    get<ErpOptions>(`${base}/erp/options`)
      .then((res) => {
        if (live && res?.windows) setWindows(res.windows)
      })
      .catch(() => {
        // The labels fall back to the current month.
      })
    return () => {
      live = false
    }
  }, [base])
  return windows
}

interface ErpSourceProps {
  base: string
  options: ErpOptions
  /** Fetched one after another, in this order. */
  kinds: ErpKind[]
  actionLabel: string
  onFiles: (kind: ErpKind, files: File[]) => void
  onBusyChange?: (busy: boolean) => void
  /** Reports whose data is still on the page: what was fetched for them stays written under the button. */
  loaded: ErpKind[]
  disabled?: boolean
}

export function ErpSource({
  base, options, kinds, actionLabel, onFiles, onBusyChange, loaded, disabled,
}: ErpSourceProps) {
  const [busy, setBusy] = useState(false)
  const [current, setCurrent] = useState<{ kind: ErpKind; jobId: string } | null>(null)
  const [errors, setErrors] = useState<string[]>([])
  const [fetched, setFetched] = useState<Partial<Record<ErpKind, Fetched>>>({})
  const queue = useRef<ErpKind[]>([])

  const ready = kinds.length > 0

  function setRunning(running: boolean) {
    setBusy(running)
    onBusyChange?.(running)
  }

  function fail(kind: ErpKind, message: string) {
    setErrors((prev) => [...prev, kinds.length > 1 ? `${LABELS[kind]}: ${message}` : message])
  }

  async function next() {
    const kind = queue.current.shift()
    if (!kind) {
      setCurrent(null)
      setRunning(false)
      return
    }
    try {
      const res = await post<{ job_id: string }>(`${base}/erp/fetch`, { kind })
      setCurrent({ kind, jobId: res.job_id })
    } catch (err) {
      fail(kind, err instanceof ApiError ? err.message : 'Could not start the ERP fetch.')
      await next()
    }
  }

  function start() {
    queue.current = [...kinds]
    setErrors([])
    setCurrent(null)
    setRunning(true)
    void next()
  }

  async function poll(jobId: string): Promise<JobState<ErpFetchResult>> {
    const job = await get<{ status: JobStatus; progress: number; phase: string; result: ErpFetchResult | null; error: string | null }>(
      `${base}/jobs/${jobId}`,
    )
    return {
      status: job.status,
      progress: (job.progress ?? 0) * 100,
      phase: job.phase,
      result: job.result ?? undefined,
      error: job.error ?? undefined,
    }
  }

  async function collect(kind: ErpKind, jobId: string, result: ErpFetchResult) {
    try {
      const files = await Promise.all(
        result.files.map(async (file, index) => {
          const res = await fetch(apiUrl(`${base}/erp/download/${jobId}?index=${index}`), { credentials: 'include' })
          if (!res.ok) throw new Error('The fetched data could not be read back. Fetch it again.')
          return new File([await res.blob()], file.name, { type: 'application/vnd.ms-excel' })
        }),
      )
      setFetched((prev) => ({ ...prev, [kind]: { ...result, jobId, at: new Date() } }))
      onFiles(kind, files)
    } catch (err) {
      fail(kind, err instanceof Error ? err.message : 'The fetched data could not be read back.')
    }
    await next()
  }

  const shown = loaded.filter((kind) => fetched[kind])

  return (
    <div className="flex flex-col gap-3 rounded-xl border border-accent/30 bg-accent/[0.06] p-4">
      <span className="flex items-center gap-2 text-sm font-semibold text-ink">
        <Database className="h-4 w-4 text-accent" /> Fetch from the ERP
      </span>

      <ul className="flex flex-col gap-1 text-sm text-ink-dim">
        {kinds.map((kind) => (
          <li key={kind}>
            <span className="font-medium text-ink">{LABELS[kind]}: </span>
            {kind === 'mrn'
              ? `receipts up to the last day of last month, ${formatIndianDate(options.windows[kind].as_of)}, that are not booked as on today, ${formatIndianDate(options.windows[kind].to)}`
              : `as on today, ${formatIndianDate(options.windows[kind].as_of)}`}
            {kind === 'po' && ', every organization'}
            {kind === 'payables' && ', every vendor and every open bill'}
          </li>
        ))}
      </ul>
      <p className="text-xs text-ink-faint">
        {kinds.includes('payables') ? (
          'This takes several minutes; keep the page open. The GL cutoff month below still applies.'
        ) : (
          <>
            The dates are fixed; there is nothing to choose. The ERP is read back to the first day of the quarter before
            the one the report is of.
            {kinds.includes('unaccounted') && ` ${REPORTING_LEVEL}`}
          </>
        )}
      </p>

      <div className="flex justify-stretch sm:justify-end">
        <Button
          type="button"
          icon={<Database className="h-4 w-4" />}
          onClick={start}
          loading={busy}
          disabled={!ready || disabled}
        >
          {actionLabel}
        </Button>
      </div>

      {current && (
        <>
          {kinds.length > 1 && <p className="text-sm font-medium text-ink-dim">Fetching {LABELS[current.kind]}</p>}
          <ProgressPanel
            jobId={current.jobId}
            poller={poll}
            onDone={(result) => void collect(current.kind, current.jobId, result ?? { files: [], empty_periods: [] })}
            onError={(message) => {
              fail(current.kind, message)
              void next()
            }}
            onStatusChange={(job) => {
              if (job.status !== 'cancelled') return
              queue.current = []
              void next()
            }}
            onCancel={() => post(`${base}/jobs/${current.jobId}/cancel`)}
          />
        </>
      )}

      {errors.map((message) => (
        <ErrorBanner key={message}>{message}</ErrorBanner>
      ))}

      {shown.map((kind) => {
        const data = fetched[kind]!
        return (
          <div key={kind} role="status" className="flex flex-col gap-1 text-xs text-ink-dim">
            <span>
              {kinds.length > 1 ? `${LABELS[kind]}: ` : ''}fetched at{' '}
              {data.at.toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' })},{' '}
              {formatIndianNumber(data.files.reduce((sum, file) => sum + file.rows, 0))} rows.
              {data.empty_periods.length > 0 && ` Nothing in ${data.empty_periods.join(', ')}.`}
            </span>
            <span className="flex flex-wrap gap-x-4 gap-y-1">
              {data.files.map((file, index) => (
                <a
                  key={file.name}
                  href={apiUrl(`${base}/erp/download/${data.jobId}?index=${index}`)}
                  className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
                >
                  <Download className="h-3.5 w-3.5" /> {file.name}
                </a>
              ))}
            </span>
          </div>
        )
      })}
    </div>
  )
}
