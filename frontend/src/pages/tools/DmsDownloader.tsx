import { useEffect, useState } from 'react'
import { CheckCircle2, Download, FileSpreadsheet, FolderDown, RotateCcw, Save, X } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { LoadingNotice } from '@/components/LoadingNotice'
import { PasswordInput } from '@/components/PasswordInput'
import { dmsReceipt } from '@/lib/receipts'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { apiUrl, del, get, post, postForm, put } from '@/lib/api'
import { formatIndianNumber } from '@/lib/regional'
import { HoldToConfirmButton } from '@/components/HoldToConfirmButton'
import { Field, Step, message } from './hsbc/parts'
import { FileDropzone } from '@/components/FileDropzone'

const BASE = '/tools/dms-invoice-downloader'
const OLD_BROWSER_KEY = 'dms-invoice-downloader:login'   // the earlier version kept the ID in the browser: tidied away

interface Status { dms_url: string; max_rows: number; max_docs_limit: number; saved_user_id: string | null }
interface UploadedList {
  token: string; name: string; sheet: string; mode: 'invoice' | 'vendor' | 'mixed'; count: number; with_vendor: number; first: string[]
  invoice_count?: number; vendor_count?: number
  all_count: number; sample_count: number; years: string[]
  repeats: { row: number; invoice: string }[]; repeat_count: number
}
interface ResultRow { row: number; invoice: string; vendor: string; status: string; files: string[]; remark: string }
interface RunResult {
  mode?: 'invoice' | 'vendor' | 'mixed'
  counts: Record<string, number>; files: number; total: number; stopped: string; rows: ResultRow[]
  download_name: string; report_name: string
}
interface JobResponse { status: JobStatus; progress: number; phase: string; result: RunResult | null; error: string | null }

const DOWNLOADED = 'Downloaded'
const NOT_FOUND = 'Not found in DMS'
const SEVERAL = 'Not downloaded - several documents'
const FAILED = 'Download failed'
const PARTLY = 'Partly downloaded'
const NONE_IN_YEARS = 'None in the years asked'
const CHECK = 'Downloaded - please check'
const OTHERS = 'Not downloaded - other vendors have this number'
const TO_LOOK_AT = [CHECK, OTHERS, SEVERAL, PARTLY, NONE_IN_YEARS]
const TONE: Record<string, string> = {
  [DOWNLOADED]: 'text-emerald-500', [NOT_FOUND]: 'text-red-500', [SEVERAL]: 'text-amber-500', [FAILED]: 'text-red-500',
  [PARTLY]: 'text-amber-500', [NONE_IN_YEARS]: 'text-amber-500', [CHECK]: 'text-amber-500', [OTHERS]: 'text-amber-500',
}

async function pollRun(jobId: string): Promise<JobState<RunResult>> {
  const job = await get<JobResponse>(`${BASE}/jobs/${jobId}`)
  return { status: job.status, progress: (job.progress ?? 0) * 100, phase: job.phase,
           result: job.result ?? undefined, error: job.error ?? undefined }
}

function download(url: string, name: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
}

export default function DmsDownloader() {
  const [status, setStatus] = useState<Status | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [userId, setUserId] = useState('')
  const [password, setPassword] = useState('')
  const [savedId, setSavedId] = useState<string | null>(null)       // the DMS ID whose password the server keeps for this user
  const [remember, setRemember] = useState(true)
  const [saving, setSaving] = useState(false)
  const [saveNote, setSaveNote] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [maxDocs, setMaxDocs] = useState(5)
  const [list, setList] = useState<UploadedList | null>(null)
  const [listBusy, setListBusy] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const [result, setResult] = useState<RunResult | null>(null)
  const [runError, setRunError] = useState<string | null>(null)
  const [panelShowsError, setPanelShowsError] = useState(false)   // the progress panel already prints a failed job's message
  const [onlyProblems, setOnlyProblems] = useState(false)

  useEffect(() => {
    get<Status>(`${BASE}/status`)
      .then((next) => {
        setStatus(next)
        setSavedId(next.saved_user_id)
        setUserId(next.saved_user_id || '')
        try { localStorage.removeItem(OLD_BROWSER_KEY) } catch { /* private window */ }
      })
      .catch((err) => setLoadError(message(err, 'The page could not be loaded.')))
  }, [])

  const active = jobId !== null && result === null && !runError

  async function chooseList(file: File | undefined) {
    if (!file) return
    setListBusy(true)
    setListError(null)
    try {
      const form = new FormData()
      form.append('file', file)
      setList(await postForm<UploadedList>(`${BASE}/list`, form))
    } catch (err) {
      setList(null)
      setListError(message(err, 'The list could not be read.'))
    } finally {
      setListBusy(false)
    }
  }

  async function run() {
    if (!list) return
    setStarting(true)
    setRunError(null)
    setPanelShowsError(false)
    setResult(null)
    setJobId(null)
    setSaveNote(null)
    setSaveError(null)
    try {
      const res = await post<{ job_id: string }>(`${BASE}/run`, {
        token: list.token, user_id: userId.trim(), password, remember, max_docs: maxDocs,
      })
      setJobId(res.job_id)
      setSavedId(remember ? userId.trim() : null)
      if (remember) setPassword('')
    } catch (err) {
      setRunError(message(err, 'The run could not be started.'))
      setStarting(false)
    }
  }

  async function saveLogin() {
    setSaving(true)
    setSaveNote(null)
    setSaveError(null)
    try {
      await put(`${BASE}/login`, { user_id: userId.trim(), password })
      setSavedId(userId.trim())
      setPassword('')
      setRemember(true)
      setSaveNote('Saved. Next time the DMS ID and password are filled in for you.')
    } catch (err) {
      setSaveError(message(err, 'The sign-in could not be saved.'))
    } finally {
      setSaving(false)
    }
  }

  async function forgetLogin() {
    setSaving(true)
    setSaveNote(null)
    setSaveError(null)
    try {
      await del(`${BASE}/login`)
      setSavedId(null)
      setRemember(false)
      setSaveNote('The saved DMS ID and password are removed.')
    } catch (err) {
      setSaveError(message(err, 'The saved sign-in could not be removed.'))
    } finally {
      setSaving(false)
    }
  }

  function startAgain() {
    if (active) return
    setJobId(null)
    setResult(null)
    setRunError(null)
  }

  if (!status) {
    return (
      <AppShell title="DMS Invoice Downloader">
        {loadError ? <ErrorBanner>{loadError}</ErrorBanner> : <LoadingNotice />}
      </AppShell>
    )
  }

  const usesSaved = !password && !!savedId && savedId.toLowerCase() === userId.trim().toLowerCase()
  const ready = !!list && !!userId.trim() && (!!password || usesSaved)
  const counts = result?.counts ?? {}
  const shown = (result?.rows ?? []).filter((r) => !onlyProblems || r.status !== DOWNLOADED)
  const vendorList = list?.mode === 'vendor'
  const mixedList = list?.mode === 'mixed'
  const vendorResult = result?.mode === 'vendor'
  const mixedResult = result?.mode === 'mixed'
  const noun = vendorResult ? 'vendor' : mixedResult ? 'row' : 'invoice'
  const listNoun = vendorList ? 'vendor' : mixedList ? 'row' : 'invoice'
  const toLookAt = TO_LOOK_AT.reduce((total, key) => total + (counts[key] ?? 0), 0)

  return (
    <AppShell title="DMS Invoice Downloader">
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="flex items-center gap-4">
          <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl"><FolderDown className="h-5 w-5" /></span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">DMS (KRYSTAL)</p>
            <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">Download invoices from the DMS</h2>
            <p className="mt-1 text-sm leading-6 text-ink-dim">
              Give an Excel list. Each row can be an <b className="font-semibold text-ink">invoice number</b>, a <b className="font-semibold text-ink">vendor</b> (name
              and/or GSTIN), or both together for that vendor's invoice, and one list may mix them. Vendor rows without a number take “All invoices”
              or “Sample invoices 5 for each F.Year”, into a folder per vendor. A report says for every row what was found.
            </p>
          </div>
        </GlassCard>

        <Step n={1} title="DMS sign-in" hint={`Signs in to ${status.dms_url} for this run only, and signs out at the end.`}>
          <div className="grid gap-4 md:grid-cols-2">
            <Field label="DMS ID">
              <input className="field-control" value={userId} disabled={active} aria-label="DMS ID" autoComplete="off"
                onChange={(e) => { setUserId(e.target.value); setSaveNote(null) }} placeholder="Your DMS user ID" />
            </Field>
            <Field label="DMS password">
              <PasswordInput className="field-control" value={password} disabled={active} aria-label="DMS password"
                autoComplete="new-password" placeholder={usesSaved ? 'Saved - type only to change it' : ''}
                onChange={(e) => { setPassword(e.target.value); setSaveNote(null) }} />
            </Field>
          </div>
          <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
            <label className="flex items-center gap-2 text-sm text-ink-dim">
              <input type="checkbox" checked={remember} disabled={active} onChange={(e) => setRemember(e.target.checked)} />
              Remember my DMS ID and password for next time
            </label>
            <div className="flex flex-col gap-2 sm:flex-row">
              {savedId && (
                <HoldToConfirmButton disabled={active || saving} onConfirm={() => void forgetLogin()}>Forget saved sign-in</HoldToConfirmButton>
              )}
              <Button variant="secondary" icon={<Save className="h-4 w-4" />} loading={saving}
                disabled={active || !userId.trim() || (!password && !usesSaved)} onClick={() => void saveLogin()}>
                Save sign-in
              </Button>
            </div>
          </div>
          <p className="text-xs leading-5 text-ink-faint">
            {savedId
              ? `Saved for your suite account only: DMS ID ${savedId} and its password (kept encrypted on the server, never shown).`
              : 'Nothing is saved yet. Tick the box (or press Save sign-in) to have the DMS ID and password filled in next time.'}
          </p>
          {saveNote && <p className="text-sm text-emerald-600 dark:text-emerald-400" role="status">{saveNote}</p>}
          {saveError && <ErrorBanner>{saveError}</ErrorBanner>}
          <p className="text-xs leading-5 text-amber-600 dark:text-amber-400">
            The DMS allows one session per ID: sign out of the DMS in your own browser before you start, or the run is refused.
            While it runs, do not sign in to the DMS with the same ID.
          </p>
        </Step>

        <Step n={2} title="Invoice and vendor list" hint={`Headings: Invoice Number, Vendor Name, GSTIN, Invoices required. Fill what you know in each row (invoice number, vendor name or GSTIN at least). Up to ${formatIndianNumber(status.max_rows)} rows.`}>
          <div className="flex flex-wrap items-center gap-3">
            <FileDropzone compact className="w-full" accept=".xlsx,.xlsm,.xlsb,.csv" inputLabel="Invoice list (Excel)" busy={listBusy} disabled={active}
              label="Drop the Excel list here, or click to choose it" onFilesSelected={(files) => void chooseList(files[0])} />
            <a className="inline-flex items-center gap-1.5 text-sm font-medium text-accent hover:underline"
              href={apiUrl(`${BASE}/template`)} download>
              <FileSpreadsheet className="h-4 w-4" />Download input format
            </a>
            {list && (
              <span className="inline-flex max-w-full items-center gap-2 rounded-lg border border-border bg-bg-soft px-3 py-1.5 text-sm text-ink">
                <span className="truncate">{list.name}</span>
                <span className="shrink-0 text-ink-dim">{formatIndianNumber(list.count)} {listNoun}{list.count === 1 ? '' : 's'}</span>
                <button type="button" aria-label="Remove the list" disabled={active} onClick={() => setList(null)} className="text-ink-faint hover:text-ink">
                  <X className="h-4 w-4" />
                </button>
              </span>
            )}
          </div>
          {list && (
            <div className="flex flex-col gap-1.5" data-testid="dms-list-summary">
              <p className="text-sm text-ink">
                <span className={`mr-2 inline-block rounded-md px-2 py-0.5 text-xs font-semibold ${vendorList ? 'tint-mint' : 'tint-sky'}`}>
                  <span className="tint-label">{vendorList ? 'Vendor list: a folder per vendor' : mixedList ? 'Mixed list: invoice numbers and vendors' : 'Invoice list: one folder'}</span>
                </span>
                {mixedList && `${formatIndianNumber(list.invoice_count ?? 0)} invoice number${list.invoice_count === 1 ? '' : 's'}, ${formatIndianNumber(list.vendor_count ?? 0)} vendor${list.vendor_count === 1 ? '' : 's'}: `}
                {(vendorList || mixedList) && `all invoices for ${formatIndianNumber(list.all_count)}, samples for ${formatIndianNumber(list.sample_count)}`}
                {(vendorList || mixedList) && list.years.length > 0 && ` · financial years ${list.years.join(', ')}`}
              </p>
              <p className="text-xs text-ink-faint">
                First: <span className="font-mono">{list.first.join(', ')}</span>{list.count > list.first.length ? ' …' : ''}
                {!vendorList && list.with_vendor > 0 ? ` · ${formatIndianNumber(list.with_vendor)} with a vendor name or GSTIN` : ''}
              </p>
            </div>
          )}
          {list && list.repeat_count > 0 && (
            <p className="text-xs text-amber-600 dark:text-amber-400">
              {formatIndianNumber(list.repeat_count)} repeated row{list.repeat_count === 1 ? '' : 's'} will be skipped
              ({list.repeats.slice(0, 3).map((r) => `row ${r.row}: ${r.invoice}`).join('; ')}{list.repeat_count > 3 ? ' …' : ''}).
            </p>
          )}
          {listError && <ErrorBanner>{listError}</ErrorBanner>}
          {!vendorList && <Field label="Documents per invoice"
            note="When more documents than this have the same invoice number (for example 001 from many vendors), none is downloaded and the report lists them: add the vendor name or GSTIN in that row to pick one.">
            <input type="number" min={1} max={status.max_docs_limit} className="field-control w-28" value={maxDocs} disabled={active}
              aria-label="Documents per invoice"
              onChange={(e) => setMaxDocs(Math.max(1, Math.min(status.max_docs_limit, Number(e.target.value) || 1)))} />
          </Field>}
        </Step>

        <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:justify-end">
          <Button variant="secondary" icon={<RotateCcw className="h-4 w-4" />} disabled={active || (!result && !runError)} onClick={startAgain}>
            Start again
          </Button>
          <Button icon={<Download className="h-4 w-4" />} loading={starting && !jobId} disabled={active || !ready} onClick={() => void run()}>
            {vendorList ? 'Download vendor-wise' : mixedList ? 'Download all of them' : 'Download the invoices'}
          </Button>
        </div>
        {runError && !jobId && <ErrorBanner>{runError}</ErrorBanner>}

        {jobId && (
          <GlassCard padding="lg" className="flex flex-col gap-5">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <h3 className="font-display text-lg font-semibold text-ink">Progress</h3>
              {result && (
                <div className="flex flex-col gap-2 sm:flex-row">
                  <Button icon={<Download className="h-4 w-4" />} onClick={() => download(apiUrl(`${BASE}/download/${jobId}`), result.download_name)}>
                    Download the files (zip)
                  </Button>
                  <Button variant="secondary" icon={<FileSpreadsheet className="h-4 w-4" />}
                    onClick={() => download(apiUrl(`${BASE}/download/${jobId}/report`), result.report_name)}>
                    Report only
                  </Button>
                </div>
              )}
            </div>
            <ProgressPanel
              jobId={jobId}
              receipt={dmsReceipt(list)}
              poller={pollRun}
              onDone={(next) => { setResult(next ?? null); setStarting(false) }}
              onError={(msg) => { setRunError(msg); setStarting(false) }}
              onStatusChange={(job) => {
                setPanelShowsError(job.status === 'error')
                if (job.status === 'cancelled') { setStarting(false); setJobId(null) }
              }}
              onCancel={() => post(`${BASE}/jobs/${jobId}/cancel`)}
            />
            {runError && !panelShowsError && <ErrorBanner>{runError}</ErrorBanner>}
            {result && (
              <div className="flex flex-col gap-4">
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <div className="subpanel p-3 text-center"><p className="text-xl font-bold text-emerald-500">{formatIndianNumber(counts[DOWNLOADED] ?? 0)}</p><p className="text-xs text-ink-faint">Downloaded</p></div>
                  <div className="subpanel p-3 text-center"><p className="text-xl font-bold text-red-500">{formatIndianNumber(counts[NOT_FOUND] ?? 0)}</p><p className="text-xs text-ink-faint">Not found</p></div>
                  <div className="subpanel p-3 text-center"><p className="text-xl font-bold text-amber-500">{formatIndianNumber(toLookAt)}</p><p className="text-xs text-ink-faint">To check or decide</p></div>
                  <div className="subpanel p-3 text-center"><p className="text-xl font-bold text-ink">{formatIndianNumber((counts[FAILED] ?? 0) + (counts['Not checked'] ?? 0))}</p><p className="text-xs text-ink-faint">Failed / not checked</p></div>
                </div>
                <p className="flex items-center gap-2 text-sm text-emerald-500">
                  <CheckCircle2 className="h-4 w-4 shrink-0" />
                  {formatIndianNumber(result.files)} file{result.files === 1 ? '' : 's'} for {formatIndianNumber(result.total)} {noun}{result.total === 1 ? '' : 's'}.{vendorResult ? ' One folder per vendor; the zip' : mixedResult ? ' A folder per vendor and one for the invoice numbers; the zip' : ' The zip'} also holds the report.
                </p>
                {result.stopped && <ErrorBanner>{result.stopped}. The rows after that are marked “Not checked” in the report.</ErrorBanner>}
                <label className="flex items-center gap-2 text-sm text-ink-dim">
                  <input type="checkbox" checked={onlyProblems} onChange={(e) => setOnlyProblems(e.target.checked)} />
                  Show only the {noun}s that were not fully downloaded
                </label>
                <div className="max-h-[28rem] overflow-auto rounded-xl border border-border">
                  <table className="w-full min-w-[40rem] text-left text-sm" data-testid="dms-results">
                    <thead className="sticky top-0 bg-bg-soft text-xs text-ink-dim">
                      <tr><th className="px-3 py-2">Row</th><th className="px-3 py-2">{vendorResult ? 'Vendor / GSTIN' : mixedResult ? 'Invoice number / vendor' : 'Invoice number'}</th><th className="px-3 py-2">Status</th><th className="px-3 py-2">Files / remarks</th></tr>
                    </thead>
                    <tbody>
                      {shown.map((r) => (
                        <tr key={`${r.row}-${r.invoice}`} className="border-t border-border align-top">
                          <td className="px-3 py-2 text-ink-faint">{r.row}</td>
                          <td className="px-3 py-2 font-mono text-xs text-ink">{r.invoice}{r.vendor ? <span className="block font-sans text-ink-faint">{r.vendor}</span> : null}</td>
                          <td className={`px-3 py-2 font-medium ${TONE[r.status] ?? 'text-ink-dim'}`}>{r.status}</td>
                          <td className="px-3 py-2 text-xs text-ink-dim">
                            {r.files.map((f) => <span key={f} className="block break-all text-ink">{f}</span>)}
                            {r.remark && <span className="block">{r.remark}</span>}
                          </td>
                        </tr>
                      ))}
                      {shown.length === 0 && <tr><td colSpan={4} className="px-3 py-4 text-center text-ink-faint">Every {noun} was downloaded.</td></tr>}
                    </tbody>
                  </table>
                </div>
                <p className="text-xs text-ink-faint">Download the files when the run ends: they are kept on the server only for a short time.</p>
              </div>
            )}
          </GlassCard>
        )}
      </div>
    </AppShell>
  )
}
