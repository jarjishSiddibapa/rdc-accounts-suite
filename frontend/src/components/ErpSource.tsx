import { useEffect, useRef, useState } from 'react'
import { Database, Download } from 'lucide-react'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { OrganizationPicker, REPORTING_LEVEL } from '@/components/OrganizationPicker'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { DatePicker } from '@/components/TemporalPicker'
import { ApiError, apiUrl, get, post } from '@/lib/api'
import { afterCutoff } from '@/lib/cutoff'
import { formatIndianNumber } from '@/lib/regional'
import { segmentClass } from '@/utils/segment'

export type ErpKind = 'unaccounted' | 'mrn' | 'po'

export interface ErpOptions {
  available: boolean
  from_date: string
  to_date: string
  /** Accounting periods such as "Dec-26", newest first. */
  periods: string[]
  default_periods: string[]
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
  /** "YYYY-MM": accounting periods after this month are not fetched. '' or absent: no cut-off. */
  cutoff?: string
}

export function ErpSource({
  base, options, kinds, actionLabel, onFiles, onBusyChange, loaded, disabled, cutoff = '',
}: ErpSourceProps) {
  const [from, setFrom] = useState(options.from_date)
  const [to, setTo] = useState(options.to_date)
  const [periods, setPeriods] = useState<string[]>(options.default_periods)
  // the Unaccounted program takes accounting periods, or a From and To Accounting Date
  const [byDate, setByDate] = useState(false)
  const [organization, setOrganization] = useState('')
  const [busy, setBusy] = useState(false)
  const [current, setCurrent] = useState<{ kind: ErpKind; jobId: string } | null>(null)
  const [errors, setErrors] = useState<string[]>([])
  const [fetched, setFetched] = useState<Partial<Record<ErpKind, Fetched>>>({})
  const queue = useRef<ErpKind[]>([])

  const usable = periods.filter((period) => !afterCutoff(period, cutoff))
  const needsPeriods = kinds.includes('unaccounted') && !byDate
  const needsDates = kinds.includes('mrn') || kinds.includes('po') || (kinds.includes('unaccounted') && byDate)
  const ready = kinds.length > 0 && (!needsPeriods || usable.length > 0) && (!needsDates || Boolean(from && to))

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
      const body =
        kind === 'unaccounted' && !byDate
          ? { kind, periods: options.periods.filter((p) => usable.includes(p)) }
          : {
              kind,
              from_date: from,
              to_date: to,
              ...(kind === 'po' && organization.trim() ? { organization: organization.trim() } : {}),
            }
      const res = await post<{ job_id: string }>(`${base}/erp/fetch`, body)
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

      {kinds.includes('unaccounted') && (
        <div className="flex flex-col gap-1.5">
          <span className="text-sm font-medium text-ink-dim">
            {kinds.length > 1 ? 'Unaccounted Transactions: chosen by' : 'Chosen by'}
          </span>
          <div className="segmented-control max-w-full self-start">
            {([[false, 'Accounting period'], [true, 'Accounting date']] as const).map(([value, label]) => (
              <button
                key={label}
                type="button"
                disabled={busy}
                onClick={() => setByDate(value)}
                className={segmentClass(byDate === value, 'sm')}
                aria-pressed={byDate === value}
              >
                {label}
              </button>
            ))}
          </div>
          <p className="text-xs text-ink-faint">{REPORTING_LEVEL}</p>
        </div>
      )}

      {needsPeriods && (
        <fieldset className="flex flex-col gap-2" disabled={busy}>
          <legend className="mb-1.5 text-sm font-medium text-ink-dim">
            {kinds.length > 1 ? 'Unaccounted Transactions: accounting periods' : 'Accounting periods'}
          </legend>
          <div className="flex flex-wrap gap-x-4 gap-y-2">
            {options.periods.map((period) => (
              <label
                key={period}
                className={`inline-flex items-center gap-2 text-sm ${afterCutoff(period, cutoff) ? 'text-ink-faint' : 'text-ink'}`}
                title={afterCutoff(period, cutoff) ? 'After the cut-off month' : undefined}
              >
                <input
                  type="checkbox"
                  disabled={afterCutoff(period, cutoff)}
                  checked={usable.includes(period)}
                  onChange={(e) =>
                    setPeriods((prev) => (e.target.checked ? [...prev, period] : prev.filter((p) => p !== period)))
                  }
                  className="h-4 w-4 accent-accent"
                />
                {period}
              </label>
            ))}
          </div>
        </fieldset>
      )}

      {needsDates && (
        <div className="flex flex-col gap-1.5">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-ink-dim">From date</span>
              <DatePicker value={from} onValueChange={setFrom} max={to || undefined} disabled={busy} />
            </label>
            <label className="flex flex-col gap-1.5 text-sm">
              <span className="font-medium text-ink-dim">To date</span>
              <DatePicker value={to} onValueChange={setTo} min={from || undefined} disabled={busy} />
            </label>
          </div>
          {kinds.includes('unaccounted') && byDate && (
            <p className="text-xs text-ink-faint">
              Unaccounted Transactions: accounting dates from the From date to the To date, both included.
            </p>
          )}
          {kinds.includes('mrn') && (
            <p className="text-xs text-ink-faint">
              Pending MRN: receipts from the From date to the To date, both included, with no invoice accounted by the To
              date.
            </p>
          )}
          {kinds.includes('po') && (
            <p className="text-xs text-ink-faint">
              Expense PO: created from the From date up to the start of the To date, as in the ERP report, so POs raised on
              the To date itself are not included.
            </p>
          )}
        </div>
      )}

      {kinds.includes('po') && (
        <OrganizationPicker base={base} value={organization} onChange={setOrganization} disabled={busy} />
      )}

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
