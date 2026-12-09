import { useCallback, useEffect, useMemo, useState } from 'react'
import { Download, FileSpreadsheet, Landmark, Play, RotateCcw, Settings2 } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { DatePicker } from '@/components/TemporalPicker'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { apiUrl, get, post, postForm } from '@/lib/api'
import { useAuth } from '@/lib/auth-context'
import { formatIndianDate, formatIndianNumber, getIndianDateInputValue } from '@/lib/regional'
import { Field, Step, message } from './hsbc/parts'
import { DashboardTable } from './bank-reco/DashboardTable'
import { ManageBanks } from './bank-reco/ManageBanks'
import { Statements } from './bank-reco/Statements'
import type { BankResult, BanksReply, RunResult } from './bank-reco/types'

const BASE = '/tools/bank-reco'
const TITLE = 'RDC Bank Reco Application'

type Scope = 'all' | 'selected' | 'one'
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

const money = (v: number | null | undefined) =>
  v === null || v === undefined ? '' : formatIndianNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

function download(url: string, name: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
}

export default function BankReco() {
  const { user } = useAuth()
  const isAdmin = user?.role === 'admin'
  const [reply, setReply] = useState<BanksReply | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [scope, setScope] = useState<Scope>('all')
  const [picked, setPicked] = useState<Set<number>>(new Set())
  const [oneId, setOneId] = useState<number | ''>('')
  const [stored, setStored] = useState<Record<string, number>>({})
  const [fromDate, setFromDate] = useState('')
  const [cutoff, setCutoff] = useState(lastMonthEnd)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)
  const [doneJob, setDoneJob] = useState<string | null>(null)
  const [result, setResult] = useState<RunResult | null>(null)
  const [managing, setManaging] = useState(false)
  const today = getIndianDateInputValue()

  const load = useCallback(() => {
    get<BanksReply>(`${BASE}/banks${isAdmin ? '?all=1' : ''}`)
      .then((r) => { setReply(r); setLoadError(null) })
      .catch((err) => setLoadError(message(err, 'The banks could not be loaded.')))
  }, [isAdmin])
  useEffect(() => { load() }, [load])

  const all = reply?.banks ?? []
  const active = useMemo(() => all.filter((b) => b.is_active), [all])
  const chosen = useMemo(() => {
    if (scope === 'all') return active
    if (scope === 'selected') return active.filter((b) => picked.has(b.id))
    return active.filter((b) => b.id === oneId)
  }, [scope, active, picked, oneId])

  const cutoffOk = /^\d{4}-\d{2}-\d{2}$/.test(cutoff) && cutoff <= today
  const fromBad = fromDate !== '' && (!/^\d{4}-\d{2}-\d{2}$/.test(fromDate) || fromDate > cutoff)
  const canRun = !busy && chosen.length > 0 && cutoffOk && !fromBad

  async function run() {
    if (!canRun) return
    setBusy(true)
    setError(null)
    setResult(null)
    setDoneJob(null)
    try {
      const form = new FormData()
      form.append('scope', scope)
      form.append('cutoff', cutoff)
      if (fromDate) form.append('from_date', fromDate)
      if (scope !== 'all') form.append('bank_ids', chosen.map((b) => b.id).join(','))
      const r = await postForm<{ job_id: string }>(`${BASE}/run`, form)
      setJobId(r.job_id)
    } catch (err) {
      setError(message(err, 'The reconciliation could not be started.'))
      setBusy(false)
    }
  }

  function finished(next: RunResult | undefined) {
    setResult(next ?? null)
    setDoneJob(jobId)
    setJobId(null)
    setBusy(false)
  }

  function failed(text: string) {
    setError(text)
    setJobId(null)
    setBusy(false)
  }

  function startAgain() {
    setResult(null)
    setError(null)
    setJobId(null)
    setDoneJob(null)
    setBusy(false)
  }

  const withStatement = chosen.filter((b) => (stored[String(b.id)] ?? 0) > 0).length
  const scopeCard = (value: Scope, title: string, text: string) => (
    <label className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 text-sm ${scope === value ? 'border-accent bg-accent/5' : 'border-border'}`}>
      <input type="radio" name="bank-reco-scope" className="mt-1" checked={scope === value} disabled={busy}
        onChange={() => setScope(value)} />
      <span>
        <span className="block font-semibold text-ink">{title}</span>
        <span className="mt-0.5 block text-xs leading-5 text-ink-dim">{text}</span>
      </span>
    </label>
  )

  return (
    <AppShell title={TITLE}>
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="flex items-center gap-4">
          <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl"><Landmark className="h-5 w-5" /></span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">Bank reconciliation</p>
            <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">RDC Bank Reconciliation Dashboard</h2>
            <p className="mt-1 text-sm leading-6 text-ink-dim">
              Reconcile every active bank, the banks you pick, or just one. Add each bank's own statement and the app checks it,
              matches every line to the ERP and fills the Dashboard: the balance as per bank comes from the statement, so there is
              no closing balance to type. Every workbook carries the Dashboard and a summary of its own bank.
            </p>
          </div>
        </GlassCard>

        <Step n={1} title="Banks" hint="Company-wide takes every active bank; or choose the banks yourself.">
          {loadError && <ErrorBanner>{loadError}</ErrorBanner>}
          <fieldset className="grid gap-3 lg:grid-cols-3" disabled={busy}>
            <legend className="sr-only">Which banks</legend>
            {scopeCard('all', 'Company-wide', `All ${formatIndianNumber(active.length)} active banks.`)}
            {scopeCard('selected', 'Selected banks', 'Tick the banks to include.')}
            {scopeCard('one', 'One bank', 'Only the bank you choose.')}
          </fieldset>
          {scope === 'selected' && (
            <ul className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {active.map((b) => (
                <li key={b.id}>
                  <label className="flex items-center gap-3 text-sm text-ink">
                    <input type="checkbox" className="h-4 w-4 accent-accent" checked={picked.has(b.id)} disabled={busy}
                      onChange={(e) => setPicked((p) => { const n = new Set(p); if (e.target.checked) n.add(b.id); else n.delete(b.id); return n })} />
                    {b.name}
                  </label>
                </li>
              ))}
            </ul>
          )}
          {scope === 'one' && (
            <Field label="Bank">
              <select className="field-control w-full max-w-sm" value={oneId} disabled={busy} aria-label="Bank"
                onChange={(e) => setOneId(e.target.value === '' ? '' : Number(e.target.value))}>
                <option value="">Choose the bank</option>
                {active.map((b) => <option key={b.id} value={b.id}>{b.name}</option>)}
              </select>
            </Field>
          )}
          {isAdmin && (
            <div>
              <Button variant="secondary" icon={<Settings2 className="h-4 w-4" />} onClick={() => setManaging((m) => !m)}>
                {managing ? 'Close Manage banks' : 'Manage banks'}
              </Button>
            </div>
          )}
        </Step>

        {isAdmin && managing && reply && <ManageBanks banks={all} layouts={reply.layouts} onChanged={load} />}

        <Step n={2} title="Period" hint="The to date is the cut-off date; the from date is optional.">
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

        <Step n={3} title="Bank statements" hint="Upload a bank's statement whenever you have it: its lines are kept, and every report of that period uses them. A bank with no stored statement for the period gets only its ERP side.">
          <Statements banks={active} inRun={new Set(chosen.map((b) => b.id))} cutoff={cutoff} fromDate={fromDate} isAdmin={isAdmin}
            busy={busy} onCoverage={setStored} />
        </Step>

        <GlassCard padding="lg" className="flex flex-col gap-4">
          <div className="flex flex-wrap items-center gap-3">
            <Button icon={<Play className="h-4 w-4" />} disabled={!canRun} onClick={() => void run()}>
              {busy ? 'Running…' : 'Run the reconciliation'}
            </Button>
            <span className="text-sm text-ink-dim">
              {chosen.length === 0 ? 'No bank chosen.' : `${formatIndianNumber(chosen.length)} bank${chosen.length === 1 ? '' : 's'}, ${formatIndianNumber(withStatement)} with a statement.`}
            </span>
            {busy && !jobId && <span className="text-sm text-ink-dim" role="status">Starting…</span>}
          </div>
          {jobId && (
            <ProgressPanel<RunResult>
              jobId={jobId}
              poller={pollRun}
              onDone={finished}
              onError={failed}
              onCancel={async () => {
                await post(`${BASE}/jobs/${jobId}/cancel`)
                startAgain()
              }}
            />
          )}
          {error && <ErrorBanner>{error}</ErrorBanner>}
        </GlassCard>

        {result && doneJob && (
          <Results result={result} jobId={doneJob} onAgain={startAgain} />
        )}
      </div>
    </AppShell>
  )
}

function Results({ result, jobId, onAgain }: { result: RunResult; jobId: string; onAgain: () => void }) {
  const bankFiles = result.files.map((f, i) => ({ ...f, index: i })).filter((f) => f.kind === 'bank')
  const main = result.files.find((f) => f.name === result.download_filename)
  return (
    <GlassCard padding="lg" className="flex flex-col gap-5" data-testid="bank-reco-result">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="min-w-0">
          <h3 className="font-display text-lg font-semibold text-ink">Dashboard</h3>
          <p className="text-sm text-ink-dim">
            {result.from_date ? `From ${formatIndianDate(result.from_date)} to cut-off ` : 'Cut-off '}{formatIndianDate(result.cutoff)}.
            Closing Balance = Balance as per ERP + Chq Issued + Receipts In Bank − Receipts Remitted − Payments in Bank;
            Control total = Balance as per Bank Statement − Closing Balance (0.00 when everything is explained).
          </p>
        </div>
        <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
          <Button variant="secondary" icon={<RotateCcw className="h-4 w-4" />} onClick={onAgain}>Start again</Button>
          <Button variant="secondary" icon={<FileSpreadsheet className="h-4 w-4" />}
            onClick={() => download(apiUrl(`${BASE}/download/${jobId}?file=dashboard`), result.dashboard_filename)}>
            Download the Dashboard
          </Button>
          <Button icon={<Download className="h-4 w-4" />}
            onClick={() => download(apiUrl(`${BASE}/download/${jobId}`), result.download_filename)}>
            {main?.kind === 'zip' ? 'Download all reports (zip)' : 'Download the report'}
          </Button>
        </div>
      </div>

      <DashboardTable banks={result.banks} asOf={result.cutoff} />

      {bankFiles.length > 1 && (
        <div className="flex flex-wrap gap-2" aria-label="Each bank's workbook">
          {bankFiles.map((f) => (
            <button key={f.index} type="button"
              className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border bg-surface px-3 text-xs font-semibold text-ink hover:border-accent/40 hover:text-accent"
              onClick={() => download(apiUrl(`${BASE}/download/${jobId}?file=${f.index}`), f.name)}>
              <Download className="h-3.5 w-3.5" /> {f.bank}
            </button>
          ))}
        </div>
      )}

      <div className="flex flex-col gap-3">
        <h3 className="font-display text-lg font-semibold text-ink">Bank-wise summary</h3>
        {result.banks.map((b) => <BankSummary key={b.id} bank={b} />)}
      </div>
    </GlassCard>
  )
}

function BankSummary({ bank }: { bank: BankResult }) {
  const c = bank.control
  const f = bank.figures
  return (
    <details className="subpanel p-3" data-testid={`bank-summary-${bank.id}`}>
      <summary className="flex cursor-pointer flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <span className="font-semibold text-ink">{bank.name}</span>
        <span className="text-ink-dim">{bank.status}</span>
        {f?.control !== null && f?.control !== undefined && (
          <span className={Math.abs(f.control) < 0.005 ? 'text-emerald-600 dark:text-emerald-400' : 'text-red-600 dark:text-red-400'}>
            Control total {money(f.control)}
          </span>
        )}
        {bank.warnings.length > 0 && <span className="text-amber-700 dark:text-amber-400">{bank.warnings.length} to check</span>}
      </summary>
      <div className="mt-3 flex flex-col gap-3 text-sm">
        {bank.note && <p className="text-amber-700 dark:text-amber-400">{bank.note}</p>}
        {bank.statement && (
          <p className="text-ink-dim">
            Statement {bank.statement.file}: {formatIndianNumber(bank.statement.lines)} lines, {bank.statement.first ? formatIndianDate(bank.statement.first) : ''} to{' '}
            {bank.statement.last ? formatIndianDate(bank.statement.last) : ''}; opening {money(bank.statement.opening)}, closing {money(bank.statement.closing)}.{' '}
            {bank.statement.proves ? 'It proves out.' : `It does not prove out (${money(bank.statement.proof_difference)}).`}
          </p>
        )}
        {c && (
          <div className="overflow-x-auto rounded-xl border border-border">
            <table className="w-full min-w-[640px] text-left text-xs sm:text-sm">
              <thead className="bg-bg-soft text-xs text-ink-dim">
                <tr><th className="px-3 py-2" /><th className="px-3 py-2 text-right">Bank total</th><th className="px-3 py-2 text-right">ERP: reconciled</th>
                  <th className="px-3 py-2 text-right">ERP: open, cleared by bank</th><th className="px-3 py-2 text-right">Not in ERP</th>
                  <th className="px-3 py-2 text-right">Previous month</th><th className="px-3 py-2 text-right">Difference</th></tr>
              </thead>
              <tbody>
                {([['Credits (money in)', c.credits], ['Debits (money out)', c.debits]] as const).map(([label, s]) => (
                  <tr key={label} className="border-t border-border">
                    <td className="px-3 py-2 text-ink">{label}</td>
                    {[s.bank_total, s.erp_reconciled, s.erp_outstanding, s.not_in_erp, s.previous_month, s.difference].map((v, i) => (
                      <td key={i} className="whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums text-ink">{money(v)}</td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {c && <p className={c.ok ? 'text-emerald-600 dark:text-emerald-400' : 'text-red-600 dark:text-red-400'}>
          {formatIndianNumber(c.tagged)} of {formatIndianNumber(c.lines)} statement lines tagged. {c.ok ? 'The control totals tie.' : 'The control totals do not tie.'}
        </p>}
        {bank.unmatched && bank.unmatched.length > 0 && (
          <ul className="list-disc pl-5 text-ink-dim">
            {bank.unmatched.map(([label, n, amt]) => <li key={label}>{label}: {formatIndianNumber(n)} entries, {money(amt)}</li>)}
          </ul>
        )}
        {bank.matching && Object.keys(bank.matching).length > 0 && (
          <p className="text-xs text-ink-faint">
            How lines were matched: {Object.entries(bank.matching).map(([how, n]) => `${how} ${formatIndianNumber(n)}`).join(' · ')}
          </p>
        )}
        {bank.warnings.map((w) => <p key={w} className="text-amber-700 dark:text-amber-400">{w}</p>)}
      </div>
    </details>
  )
}
