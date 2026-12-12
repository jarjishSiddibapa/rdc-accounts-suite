import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Landmark, Play } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { DatePicker } from '@/components/TemporalPicker'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { get, post, postForm } from '@/lib/api'
import { useAuth } from '@/lib/auth-context'
import { formatIndianNumber, getIndianDateInputValue } from '@/lib/regional'
import { segmentClass } from '@/utils/segment'
import { Field, Step, message } from './hsbc/parts'
import { ClosingTable, parseClosing } from './bank-reco/ClosingTable'
import { DashboardTab } from './bank-reco/DashboardTab'
import { ManageBanks } from './bank-reco/ManageBanks'
import { StatementsTab } from './bank-reco/StatementsTab'
import type { BanksReply, CoverageReply, DashboardListItem, RunResult, StoredDashboard } from './bank-reco/types'

const BASE = '/tools/bank-reco'
const TITLE = 'RDC Bank Reco Application'
const ISO = /^\d{4}-\d{2}-\d{2}$/

type Tab = 'dashboard' | 'run' | 'statements' | 'banks'
interface JobResponse { status: JobStatus; progress: number; phase: string; result: RunResult | null; error: string | null }

async function pollRun(jobId: string): Promise<JobState<RunResult>> {
  const job = await get<JobResponse>(`${BASE}/jobs/${jobId}`)
  return { status: job.status, progress: (job.progress ?? 0) * 100, phase: job.phase, result: job.result ?? undefined, error: job.error ?? undefined }
}

/** The last day of the previous month, as YYYY-MM-DD (India time): the usual cut-off date. */
function lastMonthEnd(): string {
  const [y, m] = getIndianDateInputValue().split('-').map(Number)
  return new Date(Date.UTC(y, m - 1, 0)).toISOString().slice(0, 10)
}

export default function BankReco() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const [tab, setTab] = useState<Tab | null>(null)
  const [reply, setReply] = useState<BanksReply | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [fromDate, setFromDate] = useState('')
  const [cutoff, setCutoff] = useState(lastMonthEnd)
  const [closing, setClosing] = useState<Record<number, string>>({})
  const [cov, setCov] = useState<CoverageReply | null>(null)
  const [statementsBank, setStatementsBank] = useState<number | ''>('')
  const [dash, setDash] = useState<StoredDashboard | null>(null)
  const [dashList, setDashList] = useState<DashboardListItem[]>([])
  const [dashId, setDashId] = useState<number | null>(null)
  const wanted = useRef<number | null>(null)
  const [dashLoading, setDashLoading] = useState(true)
  const [dashError, setDashError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)
  const today = getIndianDateInputValue()

  const load = useCallback(() => {
    get<BanksReply>(`${BASE}/banks${isAdmin ? '?all=1' : ''}`)
      .then((r) => { setReply(r); setLoadError(null) })
      .catch((err) => setLoadError(message(err, 'The banks could not be loaded.')))
  }, [isAdmin])
  useEffect(() => { load() }, [load])

  /** One kept run (the newest when id is null). A slower earlier answer never overwrites a later choice. */
  const openDash = useCallback((id: number | null) => {
    wanted.current = id
    setDashLoading(true)
    const path = id === null ? `${BASE}/dashboard/last` : `${BASE}/dashboards/${id}`
    return get<{ dashboard: StoredDashboard | null }>(path)
      .then((r) => {
        if (wanted.current !== id) return r.dashboard
        setDash(r.dashboard); setDashId(r.dashboard?.id ?? null); setDashError(null); return r.dashboard
      })
      .catch((err) => { if (wanted.current === id) setDashError(message(err, 'The reconciliation could not be loaded.')); return null })
      .finally(() => { if (wanted.current === id) setDashLoading(false) })
  }, [])

  const loadDash = useCallback((id: number | null = null) => {
    get<{ dashboards: DashboardListItem[] }>(`${BASE}/dashboards`).then((r) => setDashList(r.dashboards)).catch(() => setDashList([]))
    return openDash(id)
  }, [openDash])
  useEffect(() => {
    void loadDash().then((d) => setTab((t) => t ?? (d ? 'dashboard' : 'run')))
  }, [loadDash])

  const loadCov = useCallback(() => {
    const q = new URLSearchParams()
    if (ISO.test(cutoff)) q.set('cutoff', cutoff)
    if (ISO.test(fromDate)) q.set('from_date', fromDate)
    get<CoverageReply>(`${BASE}/statements/coverage?${q.toString()}`)
      .then(setCov)
      .catch(() => setCov(null))
  }, [cutoff, fromDate])
  useEffect(() => { loadCov() }, [loadCov])

  const all = reply?.banks ?? []
  const active = useMemo(() => all.filter((b) => b.is_active), [all])
  const chosen = active  // every run reconciles every active bank for the period

  const cutoffOk = ISO.test(cutoff) && cutoff <= today
  const fromBad = fromDate !== '' && (!ISO.test(fromDate) || fromDate > cutoff)
  const hasStatement = (id: number) => (cov?.period[String(id)]?.lines ?? 0) > 0
  const typedBad = chosen.some((b) => !hasStatement(b.id) && parseClosing(closing[b.id] ?? '') === 'bad')
  const canRun = !busy && chosen.length > 0 && cutoffOk && !fromBad && !typedBad

  const withStatement = chosen.filter((b) => hasStatement(b.id)).length
  const withTyped = chosen.filter((b) => !hasStatement(b.id) && typeof parseClosing(closing[b.id] ?? '') === 'number').length
  const erpOnly = chosen.length - withStatement - withTyped

  async function run() {
    if (!canRun) return
    setBusy(true)
    setError(null)
    try {
      const form = new FormData()
      form.append('cutoff', cutoff)
      if (fromDate) form.append('from_date', fromDate)
      for (const b of chosen) {
        const typed = hasStatement(b.id) ? null : parseClosing(closing[b.id] ?? '')
        if (typeof typed === 'number') form.append(`closing_${b.id}`, String(typed))
      }
      const r = await postForm<{ job_id: string }>(`${BASE}/run`, form)
      setJobId(r.job_id)
    } catch (err) {
      setError(message(err, 'The reconciliation could not be started.'))
      setBusy(false)
    }
  }

  async function finished(next: RunResult | undefined) {
    setJobId(null)
    setBusy(false)
    await loadDash(next?.dashboard_id ?? null)
    loadCov()
    setTab('dashboard')
  }

  function failed(text: string) {
    setError(text)
    setJobId(null)
    setBusy(false)
  }

  function openStatements(id: number) {
    setStatementsBank(id)
    setTab('statements')
  }

  const current: Tab = tab ?? 'dashboard'
  const tabs: { key: Tab; label: string }[] = [
    { key: 'dashboard', label: 'Dashboard' },
    { key: 'run', label: 'Run a reconciliation' },
    { key: 'statements', label: 'Bank statements' },
    ...(isAdmin ? [{ key: 'banks' as Tab, label: 'Manage banks' }] : []),
  ]

  return (
    <AppShell title={TITLE}>
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="flex items-center gap-4">
          <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl"><Landmark className="h-5 w-5" /></span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">Bank reconciliation</p>
            <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">RDC Bank Reconciliation Dashboard</h2>
            <p className="mt-1 text-sm leading-6 text-ink-dim">
              Choose a period and every active bank is reconciled for it. Every reconciliation is kept: open any of them to download
              the company-wide reco or a single bank's workbook. The statement's closing balance is the balance as per bank; for a
              bank with no statement you can type its closing balance instead.
            </p>
          </div>
        </GlassCard>

        <div className="segmented-control" role="tablist" aria-label="Bank Reco sections">
          {tabs.map((t) => (
            <button key={t.key} role="tab" type="button" aria-selected={current === t.key} onClick={() => setTab(t.key)}
              className={segmentClass(current === t.key)}>
              {t.label}
            </button>
          ))}
        </div>

        {loadError && <ErrorBanner>{loadError}</ErrorBanner>}

        {current === 'dashboard' && (
          <DashboardTab list={dashList} selectedId={dashId} onSelect={(id) => void openDash(id)} dash={dash}
            loading={dashLoading} error={dashError} onRun={() => setTab('run')} />
        )}

        {current === 'run' && (
          <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,1fr)_22rem]">
            <div className="flex min-w-0 flex-col gap-6">
              <Step n={1} title="Period" hint={`Every active bank (${formatIndianNumber(active.length)}) is reconciled for this period. The to date is the cut-off date; the from date is optional.`}>
                <div className="grid gap-4 sm:grid-cols-2 lg:max-w-3xl">
                  <Field label="From date (optional)"
                    note={fromBad ? 'The from date cannot be after the to date.'
                      : fromDate ? 'Only lines dated on or after this are listed.'
                      : 'Leave empty to list everything since the cash book began.'}>
                    <div className="flex gap-2">
                      <DatePicker value={fromDate} max={cutoff <= today ? cutoff : today} disabled={busy} onValueChange={setFromDate}
                        aria-label="From date (optional)" />
                      {fromDate && !busy && (
                        <button type="button" className="shrink-0 rounded-lg px-2 text-xs font-semibold text-accent hover:underline"
                          onClick={() => setFromDate('')} aria-label="Clear the from date">Clear</button>
                      )}
                    </div>
                  </Field>
                  <Field label="To date (cut-off)" note={cutoff > today ? 'The cut-off date cannot be after today.' : 'Statuses are as on this date; statement lines after it stay stored for later reports.'}>
                    <DatePicker value={cutoff} max={today} disabled={busy} onValueChange={setCutoff} aria-label="To date (cut-off)" />
                  </Field>
                </div>
              </Step>

              <Step n={2} title="Statements and closing balances"
                hint="A bank's stored statement for the period gives its closing balance. A bank without one can have its closing balance typed in here, or is reconciled on its ERP side only.">
                <ClosingTable banks={chosen} cov={cov} cutoff={cutoff} closing={closing} disabled={busy}
                  onClosing={(id, text) => setClosing((c) => ({ ...c, [id]: text }))} onOpenStatements={openStatements} />
              </Step>
            </div>

            <GlassCard padding="lg" className="flex flex-col gap-4 xl:sticky xl:top-4" data-testid="run-card">
              <div>
                <h3 className="font-display text-lg font-semibold text-ink">Run</h3>
                <p className="text-sm text-ink-dim" role="status">
                  {chosen.length === 0 ? 'There is no active bank: an admin can activate banks under Manage banks.' : (
                    <>
                      {formatIndianNumber(chosen.length)} bank{chosen.length === 1 ? '' : 's'}:{' '}
                      {formatIndianNumber(withStatement)} with a statement, {formatIndianNumber(withTyped)} with a typed closing balance, {formatIndianNumber(erpOnly)} ERP side only.
                    </>
                  )}
                </p>
              </div>
              {typedBad && <p className="text-sm text-red-600 dark:text-red-400" role="alert">A closing balance is not a number: correct it in step 2.</p>}
              <Button icon={<Play className="h-4 w-4" />} disabled={!canRun} onClick={() => void run()} className="w-full">
                {busy ? 'Running…' : 'Run the reconciliation'}
              </Button>
              {busy && !jobId && <p className="text-sm text-ink-dim" role="status">Starting…</p>}
              {jobId && (
                <ProgressPanel<RunResult>
                  jobId={jobId}
                  poller={pollRun}
                  onDone={(r) => void finished(r)}
                  onError={failed}
                  onCancel={async () => {
                    await post(`${BASE}/jobs/${jobId}/cancel`)
                    setJobId(null)
                    setBusy(false)
                  }}
                />
              )}
              {error && <ErrorBanner>{error}</ErrorBanner>}
              {!busy && dash && (
                <button type="button" className="text-left text-xs font-semibold text-accent hover:underline" onClick={() => setTab('dashboard')}>
                  See the kept reconciliations
                </button>
              )}
            </GlassCard>
          </div>
        )}

        {current === 'statements' && (
          <StatementsTab banks={all} bankId={statementsBank} onBank={setStatementsBank} isAdmin={isAdmin} onChanged={loadCov} />
        )}

        {current === 'banks' && isAdmin && reply && <ManageBanks banks={all} layouts={reply.layouts} onChanged={load} />}
      </div>
    </AppShell>
  )
}
