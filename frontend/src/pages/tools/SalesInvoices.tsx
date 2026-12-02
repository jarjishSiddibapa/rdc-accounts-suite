import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { CheckCircle2, Download, FileSpreadsheet, FileText, RefreshCw, RotateCcw, Search, Upload, X } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { LoadingNotice } from '@/components/LoadingNotice'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { DatePicker } from '@/components/TemporalPicker'
import { apiUrl, get, post, postForm } from '@/lib/api'
import { formatIndianDate, formatIndianDateTime, formatIndianNumber } from '@/lib/regional'
import {
  BASE, isEmptySelection, lastAllowedEnd, periods, selectionOf, type Chip, type PdfMaker, type Preview, type RunResult, type Status, type UploadedList,
} from '@/lib/salesInvoices'
import { Field, Step, message } from './hsbc/parts'
import { CustomerNames } from './sales-invoices/CustomerNames'
import { Pictures } from './sales-invoices/Pictures'
import { PreviewPanel } from './sales-invoices/PreviewPanel'

interface JobResponse { status: JobStatus; progress: number; phase: string; result: RunResult | null; error: string | null }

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

export default function SalesInvoices() {
  const [status, setStatus] = useState<Status | null>(null)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [numbersText, setNumbersText] = useState('')
  const [codesText, setCodesText] = useState('')
  const [chips, setChips] = useState<Chip[]>([])
  const [list, setList] = useState<UploadedList | null>(null)
  const [pdfMaker, setPdfMaker] = useState<PdfMaker>('drawn')
  const [listBusy, setListBusy] = useState(false)
  const [listError, setListError] = useState<string | null>(null)
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [checking, setChecking] = useState(false)
  const [checkError, setCheckError] = useState<string | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const [result, setResult] = useState<RunResult | null>(null)
  const [runError, setRunError] = useState<string | null>(null)
  const [refreshError, setRefreshError] = useState<string | null>(null)
  const fileInput = useRef<HTMLInputElement>(null)

  const loadStatus = useCallback(async () => {
    try {
      const next = await get<Status>(`${BASE}/status`)
      setStatus(next)
      setLoadError(null)
      setStart((s) => s || next.month_start)
      setEnd((e) => e || next.today)
    } catch (err) {
      setLoadError(message(err, 'The page could not be loaded.'))
    }
  }, [])

  useEffect(() => { void loadStatus() }, [loadStatus])

  // While the customer list is being copied from the ERP (or has not arrived yet), look again every few seconds.
  const waiting = !!status && (status.customers.running || (status.customers.count === 0 && !status.customers.last_error))
  useEffect(() => {
    if (!waiting) return
    const timer = window.setInterval(() => void loadStatus(), 3000)
    return () => window.clearInterval(timer)
  }, [waiting, loadStatus])

  const active = jobId !== null && result === null && !runError
  const selection = useMemo(
    () => selectionOf({ numbersText, codesText, chips, list, pdfMaker, start, end }),
    [numbersText, codesText, chips, list, pdfMaker, start, end],
  )
  const empty = isEmptySelection(selection)
  const latestEnd = start && status ? lastAllowedEnd(start, status.max_period_months) : undefined
  const tooLong = !!(latestEnd && end && end > latestEnd)
  const badDates = !start || !end || end < start || tooLong

  // Anything that changes the choice makes an earlier check out of date.
  useEffect(() => { setPreview(null); setCheckError(null) }, [selection])

  async function chooseList(file: File | undefined) {
    if (!file) return
    setListBusy(true)
    setListError(null)
    try {
      const form = new FormData()
      form.append('file', file)
      setList(await postForm<UploadedList>(`${BASE}/list`, form))
    } catch (err) {
      setListError(message(err, 'The list could not be read.'))
    } finally {
      setListBusy(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  async function check() {
    setChecking(true)
    setCheckError(null)
    try {
      setPreview(await post<Preview>(`${BASE}/preview`, selection, 120_000))
    } catch (err) {
      setPreview(null)
      setCheckError(message(err, 'The check could not be made.'))
    } finally {
      setChecking(false)
    }
  }

  async function run() {
    setStarting(true)
    setRunError(null)
    setResult(null)
    setJobId(null)
    try {
      const res = await post<{ job_id: string }>(`${BASE}/run`, selection)
      setJobId(res.job_id)
    } catch (err) {
      setRunError(message(err, 'The run could not be started.'))
      setStarting(false)
    }
  }

  async function refreshCustomers() {
    setRefreshError(null)
    try {
      await post(`${BASE}/customers/refresh`)
      await loadStatus()
    } catch (err) {
      setRefreshError(message(err, 'The customer list could not be refreshed.'))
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
      <AppShell title="RDC Sales Invoice Generator">
        {loadError ? <ErrorBanner>{loadError}</ErrorBanner> : <LoadingNotice />}
      </AppShell>
    )
  }

  const customers = status.customers
  const useWord = pdfMaker === 'word'
  const ready = useWord ? status.word.available : status.assets_ready
  const counts = result?.counts ?? {}
  const yes = counts['Yes'] ?? 0
  const toCheck = counts['Check - see remarks'] ?? 0
  const notMade = (counts['No'] ?? 0) + (counts['Incomplete - do not send'] ?? 0)

  return (
    <AppShell title="RDC Sales Invoice Generator">
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="flex items-center gap-4">
          <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl"><FileText className="h-5 w-5" /></span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">GST sales invoices</p>
            <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">Make invoice PDFs in bulk</h2>
            <p className="mt-1 text-sm leading-6 text-ink-dim">
              Choose the invoices by tax invoice number, customer code or customer name, and the dates. The PDFs are made from
              the ERP data and come with a status report that says which ones are ready to send.
            </p>
          </div>
        </GlassCard>

        <Pictures status={status} onDone={() => void loadStatus()} />

        <Step n={1} title="Which invoices?" hint="Fill any of the three. Every invoice that matches is made once, inside the dates of step 2.">
          <div className="grid gap-5 lg:grid-cols-2">
            <Field label="Tax invoice numbers" note="One per line, or separated by commas. Or choose an Excel list below.">
              <textarea className="field-control min-h-28 font-mono text-xs" value={numbersText} disabled={active}
                placeholder={'14CH26ARS1630\n2BG26ARS2838'} onChange={(e) => setNumbersText(e.target.value)} />
            </Field>
            <Field label="Customer codes" note="Every invoice of these customers. One per line, or separated by commas.">
              <textarea className="field-control min-h-28 font-mono text-xs" value={codesText} disabled={active}
                placeholder={'149752\n153326'} onChange={(e) => setCodesText(e.target.value)} />
            </Field>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <input ref={fileInput} type="file" accept=".xlsx,.xlsm,.xlsb" className="sr-only" aria-label="Invoice list (Excel)"
              onChange={(e) => void chooseList(e.target.files?.[0])} />
            <Button variant="secondary" icon={<Upload className="h-4 w-4" />} loading={listBusy} disabled={active}
              onClick={() => fileInput.current?.click()}>
              Choose an Excel list
            </Button>
            <a className="inline-flex items-center gap-1.5 text-sm font-medium text-accent hover:underline"
              href={apiUrl(`${BASE}/template`)} download>
              <FileSpreadsheet className="h-4 w-4" />Download input format
            </a>
            {list && (
              <span className="inline-flex max-w-full items-center gap-2 rounded-lg border border-border bg-bg-soft px-3 py-1.5 text-sm text-ink">
                <span className="truncate">{list.name}</span>
                <span className="shrink-0 text-ink-dim">{formatIndianNumber(list.count)} invoices{list.sheets.length > 1 ? ` · sheet ${list.sheet}` : ''}</span>
                <button type="button" aria-label="Remove the list" disabled={active} onClick={() => setList(null)} className="text-ink-faint hover:text-ink">
                  <X className="h-4 w-4" />
                </button>
              </span>
            )}
          </div>
          {list && list.repeat_count > 0 && (
            <p className="text-xs text-amber-600 dark:text-amber-400">
              {formatIndianNumber(list.repeat_count)} row{list.repeat_count === 1 ? '' : 's'} of the list will be skipped: {list.repeats.slice(0, 3).map((r) => `row ${r.row} (${r.why.toLowerCase()})`).join('; ')}
              {list.repeat_count > 3 ? ' …' : ''}
            </p>
          )}
          {listError && <ErrorBanner>{listError}</ErrorBanner>}

          <Field label="Customer names"
            note={<>Type to see suggestions and pick a customer, or press Enter to use what you typed: its words must all be in the
              customer’s name, and <span className="font-mono">*</span> stands for any text (<span className="font-mono">ABC*</span>,{' '}
              <span className="font-mono">*cement*</span>).</>}>
            <CustomerNames chips={chips} onChange={setChips} disabled={active} />
          </Field>

          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-faint" data-testid="sales-invoices-customer-list">
            <span>
              {customers.count > 0
                ? <>Customer names: {formatIndianNumber(customers.count)} copied from the ERP{customers.last_success_at ? `, updated ${formatIndianDateTime(customers.last_success_at)}` : ''}. Refreshed once a day.</>
                : customers.running ? 'Copying the customer names from the ERP …' : 'The customer names have not been copied from the ERP yet.'}
            </span>
            <button type="button" disabled={customers.running}
              className="inline-flex items-center gap-1 font-medium text-accent hover:underline disabled:opacity-50"
              onClick={() => void refreshCustomers()}>
              <RefreshCw className={`h-3.5 w-3.5 ${customers.running ? 'animate-spin' : ''}`} />Refresh now
            </button>
            {customers.last_error && <span className="text-red-500">{customers.last_error}</span>}
            {refreshError && <span className="text-red-500">{refreshError}</span>}
          </div>
        </Step>

        <Step n={2} title="Invoice dates" hint={`Only invoices whose ERP invoice date is inside this period are made. The period can be at most ${status?.max_period_months ?? 6} months.`}>
          <div className="grid gap-4 sm:grid-cols-2 lg:max-w-xl">
            <Field label="From"><DatePicker value={start} max={end || undefined} disabled={active} onValueChange={setStart} aria-label="From date" /></Field>
            <Field label="To"><DatePicker value={end} min={start || undefined} max={latestEnd} disabled={active} onValueChange={setEnd} aria-label="To date" /></Field>
          </div>
          <div className="flex flex-wrap gap-2">
            {periods(status.today).map((p) => (
              <Button key={p.label} variant="secondary" className="min-h-9 px-3 py-1.5" disabled={active}
                onClick={() => { setStart(p.start); setEnd(p.end) }}>{p.label}</Button>
            ))}
          </div>
          {start && end && end < start && <p className="text-xs text-red-500">The To date is before the From date.</p>}
          {tooLong && latestEnd && (
            <p className="text-xs text-red-500" data-testid="sales-invoices-period-too-long">
              The dates can be at most {status?.max_period_months} months apart: from {formatIndianDate(start)} the latest To date is {formatIndianDate(latestEnd)}.
            </p>
          )}
        </Step>

        <Step n={3} title="Check and make" hint="Check shows who the names match and how many invoices a run would make. Making them takes a few minutes for a big list.">
          <fieldset className="flex flex-col gap-2" disabled={active}>
            <legend className="mb-1 text-sm font-medium text-ink">Who makes the PDF pages?</legend>
            <div className="grid gap-3 lg:grid-cols-2">
              <label className={`flex cursor-pointer items-start gap-3 rounded-xl border p-3 text-sm ${!useWord ? 'border-accent bg-accent/5' : 'border-border'}`}>
                <input type="radio" name="pdf-maker" className="mt-1" checked={!useWord} onChange={() => setPdfMaker('drawn')} />
                <span>
                  <span className="block font-semibold text-ink">Drawn by this program <span className="font-normal text-ink-faint">(recommended)</span></span>
                  <span className="mt-0.5 block text-xs leading-5 text-ink-dim">
                    No Word needed. Fast: up to {formatIndianNumber(status.max_invoices)} invoices a run. The pages match Word's
                    in words and line breaks; an invoice with more than about 12 item lines is not made.
                  </span>
                </span>
              </label>
              <label className={`flex items-start gap-3 rounded-xl border p-3 text-sm ${useWord ? 'border-accent bg-accent/5' : 'border-border'} ${status.word.available ? 'cursor-pointer' : 'opacity-70'}`}>
                <input type="radio" name="pdf-maker" className="mt-1" checked={useWord} disabled={!status.word.available}
                  onChange={() => setPdfMaker('word')} />
                <span>
                  <span className="block font-semibold text-ink">Microsoft Word <span className="font-normal text-ink-faint">(the desktop app's way)</span></span>
                  <span className="mt-0.5 block text-xs leading-5 text-ink-dim">
                    The same pages as the desktop app, any number of item lines. Slower (about 40 a minute, one run at a time on
                    the server): up to {formatIndianNumber(status.max_invoices_word)} invoices a run. Word runs hidden on the server
                    and is stopped and restarted if it hangs.
                  </span>
                  {!status.word.available && <span className="mt-1 block text-xs text-amber-600 dark:text-amber-400" data-testid="sales-invoices-word-unavailable">Not available: {status.word.reason}</span>}
                </span>
              </label>
            </div>
          </fieldset>
          {preview && <PreviewPanel preview={preview} max={preview.max_invoices ?? (useWord ? status.max_invoices_word : status.max_invoices)} />}
          {checkError && <ErrorBanner className="whitespace-pre-wrap">{checkError}</ErrorBanner>}
          {runError && <ErrorBanner className="whitespace-pre-wrap">{runError}</ErrorBanner>}
          {!ready && <p className="text-sm text-amber-600 dark:text-amber-400">{useWord ? 'Microsoft Word cannot be used yet (see above).' : 'The invoice pictures must be set up first (see above).'}</p>}
          {empty && <p className="text-xs text-ink-faint">Give at least one tax invoice number, customer code or customer name.</p>}
          <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:justify-end">
            <Button variant="secondary" icon={<RotateCcw className="h-4 w-4" />} disabled={active || (!result && !runError)} onClick={startAgain}>
              Start again
            </Button>
            <Button variant="secondary" icon={<Search className="h-4 w-4" />} loading={checking} disabled={active || empty || badDates} onClick={() => void check()}>
              Check what will be made
            </Button>
            <Button loading={starting && !jobId} disabled={active || empty || badDates || !ready || preview?.too_many} onClick={() => void run()}>
              Make the invoices
            </Button>
          </div>
        </Step>

        {jobId && (
          <GlassCard padding="lg" className="flex flex-col gap-5" >
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <h3 className="font-display text-lg font-semibold text-ink">Progress</h3>
              {result && (
                <div className="flex flex-col gap-2 sm:flex-row">
                  <Button icon={<Download className="h-4 w-4" />} onClick={() => download(apiUrl(`${BASE}/download/${jobId}`), result.download_name)}>
                    Download the invoices (zip)
                  </Button>
                  <Button variant="secondary" icon={<FileSpreadsheet className="h-4 w-4" />}
                    onClick={() => download(apiUrl(`${BASE}/download/${jobId}/report`), result.report_name)}>
                    Status report only
                  </Button>
                </div>
              )}
            </div>
            <ProgressPanel
              jobId={jobId}
              poller={pollRun}
              onDone={(next) => { setResult(next ?? null); setStarting(false) }}
              onError={(msg) => { setRunError(msg); setStarting(false) }}
              onStatusChange={(job) => { if (job.status === 'cancelled') { setStarting(false); setJobId(null) } }}
              onCancel={() => post(`${BASE}/jobs/${jobId}/cancel`)}
            />
            {result && (
              <div className="flex flex-col gap-3">
                <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                  <div className="subpanel p-3 text-center"><p className="text-xl font-bold text-emerald-500">{formatIndianNumber(yes)}</p><p className="text-xs text-ink-faint">Ready</p></div>
                  <div className="subpanel p-3 text-center"><p className="text-xl font-bold text-amber-500">{formatIndianNumber(toCheck)}</p><p className="text-xs text-ink-faint">To check</p></div>
                  <div className="subpanel p-3 text-center"><p className="text-xl font-bold text-red-500">{formatIndianNumber(notMade)}</p><p className="text-xs text-ink-faint">Not made</p></div>
                  <div className="subpanel p-3 text-center"><p className="text-xl font-bold text-ink">{formatIndianNumber(result.left_out)}</p><p className="text-xs text-ink-faint">Left out</p></div>
                </div>
                <p className="flex items-center gap-2 text-sm text-emerald-500">
                  <CheckCircle2 className="h-4 w-4" />
                  {formatIndianNumber(result.selected)} invoices chosen for {formatIndianDate(start)} to {formatIndianDate(end)} · {result.size_mb} MB zip{result.pdf_maker === 'word' ? ' · pages made by Microsoft Word' : ''}.
                </p>
                <p className="text-xs text-ink-faint">
                  “To check” and “Not made” rows say why in the report (column Remarks). Do not send a PDF marked “Check - see remarks”
                  before reading its reason.
                </p>
              </div>
            )}
          </GlassCard>
        )}
      </div>
    </AppShell>
  )
}

