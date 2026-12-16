import { useEffect, useMemo, useState } from 'react'
import { CheckCircle2, Download, Landmark, Play, RotateCcw } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { CreatableCombobox } from '@/components/CreatableCombobox'
import { DatePicker } from '@/components/TemporalPicker'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { get, getBlob, post } from '@/lib/api'
import { registerTabOwnedJob } from '@/lib/job-lifecycle'
import { formatIndianDate, formatIndianNumber, getIndianDateInputValue } from '@/lib/regional'
import { Field, Step, message } from './hsbc/parts'

const BASE = '/tools/bank-reco-v1'
const TITLE = 'v1 Bank Reco'
const SEP = ' — '

interface Account { num: string; name: string; bank: string; currency: string; closed: boolean }
interface Totals {
  gl: number; closing: number; received: number; negotiable: number; journals: number; errors: number
  adjusted: number; difference: number
}
interface Removed { rule: string; what: string; lines: number; amount: number }
interface Result {
  download_filename: string; account: string; account_name: string; bank: string; branch: string | null
  gl_account: string; currency: string; period: string; period_start: string; period_end: string; cutoff: string
  totals: Totals; removed: Removed[]; sheets: Record<string, number>; added_payments: number; lone_reversals: number
  seconds: number
}
interface JobResponse<T> { status: JobStatus; progress: number; phase: string; result: T | null; error: string | null }
interface AccountResult { accounts: Account[] }

async function poll<T>(path: string): Promise<JobState<T>> {
  const job = await get<JobResponse<T>>(path)
  return { status: job.status, progress: (job.progress ?? 0) * 100, phase: job.phase, result: job.result ?? undefined, error: job.error ?? undefined }
}

const pollAccounts = (jobId: string) => poll<AccountResult>(`${BASE}/accounts/jobs/${jobId}`)
const pollRun = (jobId: string) => poll<Result>(`${BASE}/jobs/${jobId}`)


/** The last day of the previous month, as YYYY-MM-DD (India time): the usual cut-off date. */
function lastMonthEnd(): string {
  const [y, m] = getIndianDateInputValue().split('-').map(Number)
  const d = new Date(Date.UTC(y, m - 1, 0))
  return d.toISOString().slice(0, 10)
}

function optionText(a: Account): string {
  const extra = [a.name, a.bank && `(${a.bank})`, a.closed && '[closed]'].filter(Boolean).join(' ')
  return extra ? `${a.num}${SEP}${extra}` : a.num
}

/** 'NUM — Name (Bank)' -> 'NUM'; anything typed is taken as it is. */
function accountOf(value: string): string {
  const i = value.indexOf(SEP)
  return (i >= 0 ? value.slice(0, i) : value).trim()
}

const money = (v: number) => formatIndianNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

async function saveWorkbook(path: string, name: string) {
  const url = URL.createObjectURL(await getBlob(path))
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export default function BankReco() {
  const [accounts, setAccounts] = useState<Account[]>([])
  const [accountsError, setAccountsError] = useState<string | null>(null)
  const [loadingAccounts, setLoadingAccounts] = useState(true)
  const [accountsJob, setAccountsJob] = useState<string | null>(null)
  const [account, setAccount] = useState('')
  const [cutoff, setCutoff] = useState(lastMonthEnd)
  const [closing, setClosing] = useState('')
  const [busy, setBusy] = useState(false)
  const [downloading, setDownloading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)
  const [doneJob, setDoneJob] = useState<string | null>(null)
  const [result, setResult] = useState<Result | null>(null)
  const today = getIndianDateInputValue()

  useEffect(() => {
    let live = true
    const timer = window.setTimeout(() => {
      post<{ job_id: string }>(`${BASE}/accounts`)
        .then(({ job_id }) => {
          if (live) setAccountsJob(job_id)
          else registerTabOwnedJob(job_id)()
        })
        .catch((err) => {
          if (!live) return
          setAccountsError(message(err, 'The bank accounts could not be read from the ERP.'))
          setLoadingAccounts(false)
        })
    }, 0)
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [])

  const options = useMemo(() => accounts.map(optionText), [accounts])
  const chosen = accountOf(account)
  const known = accounts.find((a) => a.num.toUpperCase() === chosen.toUpperCase())
  const closingOk = /^[+-]?(\d+(\.\d*)?|\.\d+)$/.test(closing.replace(/[\s,]/g, ''))
  const cutoffOk = /^\d{4}-\d{2}-\d{2}$/.test(cutoff) && cutoff <= today
  const canRun = !busy && !!chosen && cutoffOk && closingOk

  async function run() {
    if (!canRun) return
    setBusy(true)
    setError(null)
    setResult(null)
    setDoneJob(null)
    try {
      const reply = await post<{ job_id: string }>(`${BASE}/run`, { account: chosen, cutoff, closing: closing.trim() })
      setJobId(reply.job_id)
    } catch (err) {
      setError(message(err, 'The reconciliation could not be started.'))
      setBusy(false)
    }
  }

  function finished(next: Result | undefined) {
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

  async function download() {
    if (!doneJob || !result || downloading) return
    setDownloading(true)
    setError(null)
    try {
      await saveWorkbook(`${BASE}/download/${doneJob}`, result.download_filename)
    } catch (err) {
      setError(message(err, 'The workbook could not be downloaded.'))
    } finally {
      setDownloading(false)
    }
  }

  const t = result?.totals
  const cur = result?.currency ? ` ${result.currency}` : ''

  return (
    <AppShell title={TITLE}>
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="flex items-center gap-4">
          <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl"><Landmark className="h-5 w-5" /></span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">Bank reconciliation</p>
            <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">RDC General Ledger Reconciliation</h2>
            <p className="mt-1 text-sm leading-6 text-ink-dim">
              Pick the bank account, the cut-off date and the bank statement closing balance. The workbook is read straight
              from the ERP with Manish sir's reconciliation rules applied: the same sheets as the reco script.
            </p>
          </div>
        </GlassCard>

        {accountsJob && (
          <ProgressPanel<AccountResult>
            jobId={accountsJob}
            poller={pollAccounts}
            onDone={(data) => {
              setAccounts(data?.accounts ?? [])
              setAccountsJob(null)
              setLoadingAccounts(false)
            }}
            onError={(text) => {
              setAccountsError(text)
              setAccountsJob(null)
              setLoadingAccounts(false)
            }}
          />
        )}

        <Step n={1} title="Parameters" hint="The same three the reco script takes: bank account, cut-off date, closing balance.">
          <div className="grid gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)]">
            <Field label="Bank account"
              note={accountsError ? accountsError
                : loadingAccounts ? 'Reading the bank accounts from the ERP…'
                : known ? `${known.name}${known.bank ? `, ${known.bank}` : ''}${known.currency ? ` (${known.currency})` : ''}${known.closed ? '. This account is closed.' : ''}`
                : `${formatIndianNumber(accounts.length)} accounts. Type a few letters or digits to find one.`}>
              <CreatableCombobox value={account} options={options} onChange={setAccount} disabled={busy}
                ariaLabel="Bank account" placeholder="Type the bank account number, name or bank"
                suggestionLabel="Bank accounts in the ERP" showAllOnOpen />
            </Field>
            <Field label="Cut-off date" note={cutoff > today ? 'The cut-off date cannot be after today.' : 'The period is the one this date falls in.'}>
              <DatePicker value={cutoff} max={today} disabled={busy} onValueChange={setCutoff} aria-label="Cut-off date" />
            </Field>
            <Field label="Bank statement closing balance"
              note={closing && !closingOk ? 'Enter a number, e.g. -12345678.90 (commas are fine).' : 'As on the cut-off date; negative for an overdraft.'}>
              <input className="field-control w-full" inputMode="decimal" aria-label="Bank statement closing balance"
                placeholder="-12345678.90" value={closing} disabled={busy}
                onChange={(e) => setClosing(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') void run() }} />
            </Field>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <Button icon={<Play className="h-4 w-4" />} disabled={!canRun} onClick={() => void run()}>
              {busy ? 'Running…' : 'Run the reconciliation'}
            </Button>
            {busy && !jobId && <span className="text-sm text-ink-dim" role="status">Starting…</span>}
          </div>
          {jobId && (
            <ProgressPanel<Result>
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
        </Step>

        {result && t && doneJob && (
          <GlassCard padding="lg" className="flex flex-col gap-5" data-testid="bank-reco-v1-result">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="min-w-0">
                <h3 className="font-display text-lg font-semibold text-ink">Result</h3>
                <p className="text-sm text-ink-dim">
                  {result.account} ({result.account_name}), {result.bank}. Period {result.period}, cut-off{' '}
                  {formatIndianDate(result.cutoff)}. Read in {formatIndianNumber(result.seconds)} s.
                </p>
              </div>
              <div className="flex flex-col gap-2 sm:flex-row">
                <Button variant="secondary" icon={<RotateCcw className="h-4 w-4" />} onClick={startAgain}>Start again</Button>
                <Button icon={<Download className="h-4 w-4" />} loading={downloading}
                  onClick={() => void download()}>
                  Download the workbook
                </Button>
              </div>
            </div>

            <div className="overflow-x-auto rounded-xl border border-border">
              <table className="w-full text-sm">
                <tbody>
                  {([
                    ['General Ledger Cash Account Balance', t.gl, false],
                    ['Bank Statement Closing Balance', t.closing, false],
                    ["+ Payment received, but not credited by bank (sheet 'Received, not credited by bank')", t.received, false],
                    ["- Cheque issued by us, but not clear in bank (sheet 'Negotiable')", t.negotiable, false],
                    ["+/- Journal entries (sheet 'Journal entries')", t.journals, false],
                    ['+/- Lines marked as errors', t.errors, false],
                    ['Adjusted Bank Statement Balance', t.adjusted, true],
                  ] as [string, number, boolean][]).map(([label, v, strong]) => (
                    <tr key={label} className={`border-t border-border first:border-t-0 ${strong ? 'bg-bg-soft font-semibold' : ''}`}>
                      <td className={`px-3 py-2 ${strong ? 'text-ink' : 'text-ink-dim'}`}>{label}</td>
                      <td className="whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums text-ink">{money(v)}</td>
                    </tr>
                  ))}
                  <tr className="border-t border-border font-semibold">
                    <td className="px-3 py-2 text-ink">DIFFERENCE (GL Cash Account Balance - Adjusted Bank Statement Balance){cur}</td>
                    <td className={`whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums ${Math.abs(t.difference) < 0.005 ? 'text-emerald-500' : 'text-amber-600 dark:text-amber-400'}`}>
                      {money(t.difference)}
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            {Math.abs(t.difference) < 0.005 && (
              <p className="flex items-center gap-2 text-sm text-emerald-500">
                <CheckCircle2 className="h-4 w-4 shrink-0" /> The GL cash account balance and the adjusted bank statement balance agree.
              </p>
            )}

            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              {Object.entries(result.sheets).map(([sheet, n]) => (
                <div key={sheet} className="subpanel p-3 text-center">
                  <p className="text-xl font-bold text-ink">{formatIndianNumber(n)}</p>
                  <p className="text-xs text-ink-faint">{sheet}</p>
                </div>
              ))}
            </div>

            {result.removed.length > 0 && (
              <div className="overflow-x-auto rounded-xl border border-border">
                <table className="w-full text-left text-xs sm:text-sm">
                  <thead className="bg-bg-soft text-xs text-ink-dim">
                    <tr><th className="hidden px-3 py-2 sm:table-cell">Rule</th><th className="px-3 py-2">Removed by the rules</th>
                      <th className="hidden px-3 py-2 text-right sm:table-cell">Lines</th><th className="px-3 py-2 text-right">Amount</th></tr>
                  </thead>
                  <tbody>
                    {result.removed.map((r, i) => (
                      <tr key={i} className="border-t border-border align-top">
                        <td className="hidden px-3 py-2 text-ink-faint sm:table-cell">{r.rule}</td>
                        <td className="px-3 py-2 text-ink-dim"><span className="text-ink-faint sm:hidden">Rule {r.rule}: </span>{r.what}<span className="mt-0.5 block text-ink-faint sm:hidden">{formatIndianNumber(r.lines)} line{r.lines === 1 ? '' : 's'}</span></td>
                        <td className="hidden px-3 py-2 text-right tabular-nums text-ink sm:table-cell">{formatIndianNumber(r.lines)}</td>
                        <td className="whitespace-nowrap px-3 py-2 text-right font-mono tabular-nums text-ink">{money(r.amount)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {(result.added_payments > 0 || result.lone_reversals > 0) && (
              <p className="text-xs text-ink-faint">
                {result.added_payments > 0 && `${formatIndianNumber(result.added_payments)} payment(s) outstanding on the cut-off date but reconciled or voided later were added. `}
                {result.lone_reversals > 0 && `${formatIndianNumber(result.lone_reversals)} reversal line(s) were kept with a note (no offsetting line found).`}
              </p>
            )}
          </GlassCard>
        )}
      </div>
    </AppShell>
  )
}
