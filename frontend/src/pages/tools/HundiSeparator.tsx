import { useState } from 'react'
import { CheckCircle2, Download, FileSpreadsheet, RotateCcw, Split } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { FileDropzone } from '@/components/FileDropzone'
import { ProgressPanel, type JobState, type JobStatus } from '@/components/ProgressPanel'
import { apiUrl, get, post, postForm } from '@/lib/api'
import { EXCEL_ACCEPT } from '@/lib/fileTypes'
import { formatIndianNumber } from '@/lib/regional'
import { Field, Step, message } from './hsbc/parts'

const BASE = '/tools/hundi-party-separator'
const TITLE = 'RDC HUNDI number & Party Name Separator'

interface PreviewRow { row: number; description: string; hundi: string; party: string; kind: string; remark: string }
interface Counts { rows: number; neft: number; ft: number; other: number; blank: number; split: number; check: number }
interface Result {
  token: string; file_name: string; download_name: string; sheet: string; heading_row: number | null
  sheets_with_column: string[]; added_headings: string[]; counts: Counts; preview: PreviewRow[]; preview_limit: number
}

interface JobResponse { status: JobStatus; progress: number; phase: string; result: Result | null; error: string | null }

async function pollFill(jobId: string): Promise<JobState<Result>> {
  const job = await get<JobResponse>(`${BASE}/jobs/${jobId}`)
  return { status: job.status, progress: (job.progress ?? 0) * 100, phase: job.phase, result: job.result ?? undefined, error: job.error ?? undefined }
}

function download(url: string, name: string) {
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
}

function Tile({ value, label, tone = 'text-ink' }: { value: number; label: string; tone?: string }) {
  return (
    <div className="subpanel p-3 text-center">
      <p className={`text-xl font-bold ${tone}`}>{formatIndianNumber(value)}</p>
      <p className="text-xs text-ink-faint">{label}</p>
    </div>
  )
}

export default function HundiSeparator() {
  const [file, setFile] = useState<File | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<Result | null>(null)
  const [jobId, setJobId] = useState<string | null>(null)

  async function process(next: File, sheet?: string) {
    setBusy(true)
    setError(null)
    setJobId(null)
    try {
      const form = new FormData()
      form.append('file', next)
      if (sheet) form.append('sheet', sheet)
      const reply = await postForm<{ job_id: string }>(`${BASE}/process`, form)
      setJobId(reply.job_id)          // the progress bar takes over; busy ends when the job does
    } catch (err) {
      setResult(null)
      setError(message(err, 'The file could not be read.'))
      setBusy(false)
    }
  }

  function finished(next: Result | undefined) {
    setResult(next ?? null)
    setJobId(null)
    setBusy(false)
  }

  function failed(text: string) {
    setResult(null)
    setError(text)
    setJobId(null)
    setBusy(false)
  }

  function choose(files: File[]) {
    const next = files[0]
    if (!next || busy) return
    setFile(next)
    void process(next)
  }

  function startAgain() {
    setFile(null)
    setResult(null)
    setError(null)
    setJobId(null)
    setBusy(false)
  }

  const counts = result?.counts
  const rows = result?.preview ?? []
  const kept = counts ? counts.neft + counts.ft : 0

  return (
    <AppShell title={TITLE}>
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="flex items-center gap-4">
          <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl"><Split className="h-5 w-5" /></span>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">Bank statement</p>
            <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">Fill in the HUNDI number and the party name</h2>
            <p className="mt-1 text-sm leading-6 text-ink-dim">
              Upload the bank statement as it is. On every NEFT and FT row, the party name is filled into Bank Party Name and
              the HUNDI number into ERP Doc No, both taken from the Transaction Description. Every other row and cell stays as it was.
            </p>
          </div>
        </GlassCard>

        <Step n={1} title="Bank statement"
          hint="The HDFC statement as downloaded (.xls), or saved as .xlsx. The columns are found by their headings.">
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="secondary" icon={<FileSpreadsheet className="h-4 w-4" />}
              onClick={() => download(apiUrl(`${BASE}/template`), 'HUNDI_Party_Separator_Input_Format.xlsx')}>
              Download input format
            </Button>
            <span className="text-xs text-ink-faint">The statement's layout, with made-up rows.</span>
          </div>
          <FileDropzone
            accept={EXCEL_ACCEPT}
            label={busy ? 'Reading the file…' : 'Drag & drop the bank statement here, or click to browse'}
            hint="Excel (.xls, .xlsx)"
            files={file ? [file] : []}
            onFilesSelected={choose}
            onRemove={busy ? undefined : startAgain}
          />
          {busy && !jobId && <p className="text-sm text-ink-dim" role="status">Uploading the statement…</p>}
          {jobId && (
            <ProgressPanel<Result>
              jobId={jobId}
              poller={pollFill}
              onDone={finished}
              onError={failed}
              onCancel={async () => {
                await post(`${BASE}/jobs/${jobId}/cancel`)
                startAgain()
              }}
            />
          )}
          {error && <ErrorBanner>{error}</ErrorBanner>}
          {result && result.sheets_with_column.length > 1 && file && (
            <Field label="Sheet"
              note={`${result.sheets_with_column.length} sheets have a Transaction Description column. The first one is used unless you choose another.`}>
              <select className="field-control sm:w-80" aria-label="Sheet" value={result.sheet} disabled={busy}
                onChange={(e) => void process(file, e.target.value)}>
                {result.sheets_with_column.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
            </Field>
          )}
        </Step>

        {result && counts && (
          <GlassCard padding="lg" className="flex flex-col gap-5">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <h3 className="font-display text-lg font-semibold text-ink">Result</h3>
              <div className="flex flex-col gap-2 sm:flex-row">
                <Button variant="secondary" icon={<RotateCcw className="h-4 w-4" />} disabled={busy} onClick={startAgain}>
                  Start again
                </Button>
                <Button icon={<Download className="h-4 w-4" />} disabled={busy}
                  onClick={() => download(apiUrl(`${BASE}/download/${result.token}`), result.download_name)}>
                  Download the filled statement
                </Button>
              </div>
            </div>
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Tile value={counts.split} label="HUNDI numbers filled" tone="text-emerald-500" />
              <Tile value={counts.neft} label="NEFT rows" />
              <Tile value={counts.ft} label="FT rows" />
              <Tile value={counts.other} label="Other rows (left as they are)" tone="text-ink-dim" />
            </div>
            <p className="flex items-start gap-2 text-sm text-emerald-500">
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
              <span>
                {formatIndianNumber(counts.rows)} row{counts.rows === 1 ? '' : 's'} read
                {result.sheet ? ` from the sheet “${result.sheet}”` : ''}
                {result.heading_row ? ` (heading on row ${result.heading_row})` : ''}.
                Bank Party Name and ERP Doc No are filled on the {formatIndianNumber(kept)} NEFT and FT row{kept === 1 ? '' : 's'}.
                {result.added_headings.length > 0 ? ` The statement had no ${result.added_headings.join(' or ')} column, so it was added.` : ''}
              </span>
            </p>
            {counts.check > 0 && (
              <p className="text-sm text-amber-600 dark:text-amber-400">
                {formatIndianNumber(counts.check)} NEFT/FT row{counts.check === 1 ? '' : 's'} got no HUNDI number (ERP Doc No left empty): the note below says why.
              </p>
            )}
            <div className="max-h-[32rem] overflow-auto rounded-xl border border-border">
              <table className="w-full min-w-[48rem] text-left text-sm" data-testid="hundi-results">
                <thead className="sticky top-0 bg-bg-soft text-xs text-ink-dim">
                  <tr>
                    <th className="px-3 py-2" title="Row in the statement">Row</th><th className="px-3 py-2">Transaction Description</th>
                    <th className="px-3 py-2">Bank Party Name</th><th className="px-3 py-2">ERP Doc No</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((r) => (
                    <tr key={r.row} className="border-t border-border align-top">
                      <td className="px-3 py-2 text-ink-faint">{r.row}</td>
                      <td className="break-all px-3 py-2 font-mono text-xs text-ink-dim">{r.description}</td>
                      <td className="px-3 py-2 text-ink">{r.party}</td>
                      <td className="whitespace-nowrap px-3 py-2 font-mono text-xs font-semibold text-ink">
                        {r.hundi}
                        {r.remark && <span className="block max-w-[14rem] whitespace-normal font-sans font-normal text-amber-600 dark:text-amber-400">{r.remark}</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {kept > result.preview_limit && (
              <p className="text-xs text-ink-faint">
                The first {formatIndianNumber(result.preview_limit)} NEFT/FT rows are shown here; the statement has all {formatIndianNumber(kept)} filled.
              </p>
            )}
          </GlassCard>
        )}
      </div>
    </AppShell>
  )
}
