import { useEffect, useRef, useState } from 'react'
import { Ban, CheckCircle2, XCircle } from 'lucide-react'
import { cn } from '@/utils/cn'
import { ApiError } from '@/lib/api'
import { registerTabOwnedJob, settleTabOwnedJob } from '@/lib/job-lifecycle'
import { Button } from '@/components/Button'
import { LoadingWord, LogoLoader } from '@/components/LogoLoader'
import { PRINT_MS, ReceiptPrinter, type PrinterStage, type ReceiptContent } from '@/components/ReceiptPrinter'
import { ScrambleText } from '@/components/ScrambleText'
import { visibleErrorMessage } from '@/lib/error-visibility'

// How long to keep retrying a poll that's failing for a transient reason
// (a dropped connection, or the server being briefly slow to respond) before
// finally reporting the job as failed. A momentary network hiccup must not
// manufacture a failure while the server is still inside the tab lease's
// fallback window.
const TRANSIENT_RETRY_BUDGET_MS = 2 * 60_000

export type JobStatus = 'queued' | 'running' | 'done' | 'error' | 'cancelled'

export interface JobState<TResult = unknown> {
  status: JobStatus
  progress?: number // 0-100
  phase?: string
  result?: TResult
  error?: string
}

interface ProgressPanelProps<TResult = unknown> {
  jobId: string | null
  poller: (jobId: string) => Promise<JobState<TResult>>
  intervalMs?: number
  onDone?: (result: TResult | undefined) => void
  onError?: (error: string) => void
  onStatusChange?: (job: JobState<TResult>) => void
  /** Called when the user clicks Cancel. Omit to not show a Cancel button
   * at all (e.g. a send/dispatch job that shouldn't be interrupted mid-way). */
  onCancel?: () => void | Promise<void>
  /** Irreversible dispatch jobs continue server-side if their tab closes. */
  cancelOnTabClose?: boolean
  /** For invoice and receipt jobs: show a receipt printer that prints this summary when the job ends. */
  receipt?: (result: TResult | undefined) => ReceiptContent
  className?: string
}

/**
 * Polls `poller(jobId)` every `intervalMs` while the job status is "queued"
 * or "running", rendering a progress bar and phase text. Stops polling as
 * soon as the job reaches "done" or "error" and fires the matching callback
 * exactly once.
 */
export function ProgressPanel<TResult = unknown>({
  jobId,
  poller,
  intervalMs = 800,
  onDone,
  onError,
  onStatusChange,
  onCancel,
  cancelOnTabClose = true,
  receipt,
  className,
}: ProgressPanelProps<TResult>) {
  const [job, setJob] = useState<JobState<TResult> | null>(null)
  const [cancelling, setCancelling] = useState(false)
  const settledRef = useRef(false)
  const [printed, setPrinted] = useState(false)
  const timing = useJobClock(jobId, job?.status, job?.progress ?? 0)

  useEffect(() => {
    if (job?.status !== 'done') {
      setPrinted(false)
      return
    }
    const timer = setTimeout(() => setPrinted(true), PRINT_MS)
    return () => clearTimeout(timer)
  }, [job?.status])

  useEffect(() => {
    settledRef.current = false
    setJob(null)
    setCancelling(false)
    if (!jobId) return

    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let firstTransientFailureAt: number | null = null
    const unregisterJob = cancelOnTabClose ? registerTabOwnedJob(jobId) : undefined

    const tick = async () => {
      try {
        const next = await poller(jobId)
        if (cancelled) return
        firstTransientFailureAt = null
        setJob(next)
        onStatusChange?.(next)

        if (next.status === 'done' && !settledRef.current) {
          settledRef.current = true
          settleTabOwnedJob(jobId)
          onDone?.(next.result)
          return
        }
        if (next.status === 'error' && !settledRef.current) {
          settledRef.current = true
          settleTabOwnedJob(jobId)
          onError?.(visibleErrorMessage(next.error ?? 'Job failed'))
          return
        }
        if (next.status === 'cancelled') {
          settleTabOwnedJob(jobId)
          return
        }
        timer = setTimeout(tick, intervalMs)
      } catch (err) {
        if (cancelled) return
        // A dropped connection or a slow-to-respond server (status 0 or a
        // client-side abort/timeout) says nothing about whether the job
        // itself is still running while this tab remains leased. Keep polling
        // instead of reporting a false failure. A real application error (for
        // example, a 404 because the job does not exist) fails immediately
        // because retrying cannot fix it.
        const isTransient = err instanceof ApiError && (err.status === 0 || err.status === 408)
        if (isTransient) {
          const now = Date.now()
          if (firstTransientFailureAt === null) firstTransientFailureAt = now
          if (now - firstTransientFailureAt < TRANSIENT_RETRY_BUDGET_MS) {
            timer = setTimeout(tick, intervalMs)
            return
          }
        }
        if (!settledRef.current) {
          settledRef.current = true
          onError?.(visibleErrorMessage(err instanceof Error ? err.message : 'Job polling failed'))
        }
      }
    }

    void tick()

    return () => {
      cancelled = true
      if (timer) clearTimeout(timer)
      unregisterJob?.()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId, intervalMs, cancelOnTabClose])

  if (!jobId || !job) return null

  const progress = Math.min(100, Math.max(0, job.progress ?? 0))

  const isActive = job.status === 'queued' || job.status === 'running'

  const percent = job.status === 'done' ? 100 : Math.round(progress)
  const cancelButton = onCancel && isActive && (
    <Button
      type="button"
      variant="danger"
      icon={<Ban className="h-3.5 w-3.5" />}
      loading={cancelling}
      onClick={() => {
        setCancelling(true)
        void Promise.resolve(onCancel()).finally(() => setCancelling(false))
      }}
      className="w-auto min-h-8 px-3 py-1 text-xs sm:w-auto"
    >
      Cancel
    </Button>
  )
  const bar = (
    <div
      role="progressbar"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={percent}
      className="h-2.5 w-full overflow-hidden rounded-full border border-border/70 bg-bg-soft shadow-inner"
    >
      <div
        className={cn(
          'h-full rounded-full transition-[width,background-color] duration-300',
          job.status === 'error' || job.status === 'cancelled' ? 'bg-red-500' : 'progress-shimmer bg-accent',
        )}
        style={{ width: `${job.status === 'done' ? 100 : progress}%` }}
      />
    </div>
  )
  const failure = job.status === 'error' && job.error && (
    <p className="text-sm text-red-500">{visibleErrorMessage(job.error)}</p>
  )

  if (receipt) {
    const stage: PrinterStage = job.status === 'done' ? (printed ? 'complete' : 'printing')
      : job.status === 'error' || job.status === 'cancelled' ? 'failed' : 'processing'
    const content = receipt(job.status === 'done' ? job.result : undefined)
    return (
      <div className={cn('subpanel flex flex-col items-center gap-3 p-4', className)}>
        <ReceiptPrinter
          content={stage === 'failed' ? { ...content, done: statusLabel(job.status) } : content}
          stage={stage}
          status={stage === 'failed' ? statusLabel(job.status) : job.phase}
          action={cancelButton || undefined}
        />
        {isActive && (
          <div className="flex w-full max-w-sm flex-col gap-1.5">
            {bar}
            <p className="flex justify-between text-xs tabular-nums text-ink-faint"><span>{timing}</span><span>{percent}%</span></p>
          </div>
        )}
        {failure}
      </div>
    )
  }

  return (
    <div className={cn('subpanel flex flex-col gap-3 p-4', className)}>
      {(isActive || job.status === 'done') && (
        <LogoLoader size={190} done={job.status === 'done'} className="self-center" />
      )}
      {isActive && <LoadingWord className="-mt-1 self-center" />}
      <div className="flex items-center gap-2 text-sm text-ink-dim">
        {job.status === 'error' || job.status === 'cancelled' ? (
          <XCircle className="h-4 w-4 text-red-500" />
        ) : job.status === 'done' ? (
          <CheckCircle2 className="h-4 w-4 text-emerald-500" />
        ) : null}
        <span className="min-w-0 flex-1" role="status">
          {!isActive && statusLabel(job.status)}
          {isActive && (job.phase ? <ScrambleText text={job.phase} className="block" /> : <span className="sr-only">Working</span>)}
          {isActive && timing && <span className="mt-0.5 block text-xs font-normal tabular-nums text-ink-faint">{timing}</span>}
        </span>
        {job.status !== 'error' && job.status !== 'cancelled' && (
          <span className="font-mono text-xs font-semibold tabular-nums text-ink">{percent}%</span>
        )}
        {cancelButton}
      </div>
      {bar}
      {failure}
    </div>
  )
}

function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  return m < 60 ? `${m}m ${String(s % 60).padStart(2, '0')}s` : `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, '0')}m`
}

/**
 * Time taken so far (and, once there is enough to go on, roughly how much is left), while a job runs.
 * Also puts the percentage in the browser tab, so it can be followed from another tab.
 */
function useJobClock(jobId: string | null, status: JobStatus | undefined, progress: number): string {
  const started = useRef<{ id: string; at: number } | null>(null)
  const [now, setNow] = useState(() => Date.now())
  const active = !!jobId && (status === 'queued' || status === 'running')

  if (jobId && started.current?.id !== jobId) started.current = { id: jobId, at: Date.now() }

  useEffect(() => {
    if (!active) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [active])

  const percent = Math.round(Math.min(100, Math.max(0, progress)))
  useEffect(() => {
    if (!active) return
    const title = document.title.replace(/^\d+% · /, '')
    document.title = `${percent}% · ${title}`
    return () => {
      document.title = title
    }
  }, [active, percent])

  if (!active || !started.current) return ''
  const taken = (now - started.current.at) / 1000
  if (taken < 3) return ''
  const left = percent >= 15 && percent < 98 && taken >= 15 ? ` · about ${duration((taken / percent) * (100 - percent))} left` : ''
  return `${duration(taken)} so far${left}`
}

function statusLabel(status: JobStatus): string {
  switch (status) {
    case 'queued':
      return 'Queued'
    case 'running':
      return 'Working'
    case 'done':
      return 'Done'
    case 'error':
      return 'Failed'
    case 'cancelled':
      return 'Cancelled'
  }
}
