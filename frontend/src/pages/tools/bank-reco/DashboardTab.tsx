import { useMemo } from 'react'
import { Building2, Download, FileSpreadsheet, LayoutDashboard, Play } from 'lucide-react'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { apiUrl } from '@/lib/api'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import { DashboardTable } from './DashboardTable'
import { BankSummary } from './BankSummary'
import type { RunResult, StoredDashboard } from './types'

const BASE = '/tools/bank-reco'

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

/** "09 Dec 2026, 02:35 pm": the stored time is UTC, shown in India time. */
function stamp(iso: string): string {
  const d = new Date(iso.endsWith('Z') ? iso : `${iso}Z`)
  if (Number.isNaN(d.getTime())) return formatIndianDate(iso.slice(0, 10))
  const date = new Intl.DateTimeFormat('en-IN', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata' }).format(d)
  const time = new Intl.DateTimeFormat('en-IN', { hour: '2-digit', minute: '2-digit', hour12: true, timeZone: 'Asia/Kolkata' }).format(d)
  return `${date}, ${time}`
}

/**
 * The Dashboard of the last run, as it was left on the server: it is here whenever the page is opened, by whoever
 * generated it, with the Excel to download. A run made in this visit also offers its own workbooks.
 */
export function DashboardTab({ dash, loading, error, run, onRun }: {
  dash: StoredDashboard | null; loading: boolean; error: string | null
  run: { result: RunResult; jobId: string } | null; onRun: () => void
}) {
  const banks = dash?.banks ?? []
  const kpi = useMemo(() => {
    const tie = banks.filter((b) => b.figures?.control !== null && b.figures?.control !== undefined && Math.abs(b.figures.control) < 0.005).length
    const differ = banks.filter((b) => b.figures?.control !== null && b.figures?.control !== undefined && Math.abs(b.figures.control) >= 0.005).length
    const erpOnly = banks.filter((b) => b.figures && (b.figures.control === null || b.figures.control === undefined)).length
    const none = banks.filter((b) => !b.figures).length
    const look = banks.filter((b) => !b.figures || b.warnings.length > 0 || (b.figures.control !== null && b.figures.control !== undefined && Math.abs(b.figures.control) >= 0.005)).length
    return { tie, differ, erpOnly, none, look }
  }, [banks])

  if (loading && !dash) {
    return <GlassCard padding="lg" className="text-sm text-ink-dim" role="status">Loading the last Dashboard…</GlassCard>
  }
  if (!dash) {
    return (
      <GlassCard padding="lg" className="flex flex-col items-start gap-4" data-testid="dashboard-empty">
        <span className="icon-tile grid h-12 w-12 place-items-center rounded-xl"><LayoutDashboard className="h-5 w-5" /></span>
        <div>
          <h3 className="font-display text-lg font-semibold text-ink">No Dashboard yet</h3>
          <p className="mt-1 text-sm text-ink-dim">{error ?? 'Nobody has run the reconciliation yet. The Dashboard of the last run is kept here for everyone to see.'}</p>
        </div>
        <Button icon={<Play className="h-4 w-4" />} onClick={onRun}>Run a reconciliation</Button>
      </GlassCard>
    )
  }

  const mine = run && run.result.cutoff === dash.cutoff ? run : null
  const bankFiles = mine ? mine.result.files.map((f, i) => ({ ...f, index: i })).filter((f) => f.kind === 'bank') : []
  const main = mine?.result.files.find((f) => f.name === mine.result.download_filename)
  const total = (k: 'erp' | 'closing') => banks.reduce((a, b) => a + (b.figures?.[k] ?? 0), 0)
  const fileName = `RDC Bank Reco Dashboard - cut-off ${dash.cutoff}.xlsx`
  const companyName = `RDC Bank Reco - Company-wide - cut-off ${dash.cutoff}.xlsx`

  return (
    <div className="flex flex-col gap-6" data-testid="bank-reco-result">
      <GlassCard padding="lg" className="flex flex-col gap-5">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">Last generated Dashboard</p>
            <h3 className="mt-1 font-display text-xl font-semibold text-ink">
              {dash.from_date ? `${formatIndianDate(dash.from_date)} to ` : 'As on '}{formatIndianDate(dash.cutoff)}
            </h3>
            <p className="mt-1 text-sm text-ink-dim" data-testid="dashboard-generated">
              Generated {stamp(dash.created_at)}{dash.created_by_name ? ` by ${dash.created_by_name}` : ''} · {formatIndianNumber(banks.length)} bank{banks.length === 1 ? '' : 's'}
            </p>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
            {dash.has_company && (
              <Button icon={<Building2 className="h-4 w-4" />}
                onClick={() => download(apiUrl(`${BASE}/dashboard/last/company`), companyName)}>
                Company-wide reco (Excel)
              </Button>
            )}
            <Button variant={dash.has_company ? 'secondary' : 'primary'} icon={<FileSpreadsheet className="h-4 w-4" />}
              onClick={() => download(apiUrl(`${BASE}/dashboard/last/download`), fileName)}>
              Dashboard only (Excel)
            </Button>
            {mine && (
              <Button variant="secondary" icon={<Download className="h-4 w-4" />}
                onClick={() => download(apiUrl(`${BASE}/download/${mine.jobId}`), mine.result.download_filename)}>
                {main?.kind === 'zip' ? 'All bank reports (zip)' : 'Download the bank report'}
              </Button>
            )}
            <Button variant="secondary" icon={<Play className="h-4 w-4" />} onClick={onRun}>New reconciliation</Button>
          </div>
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Tile label="Balance as per ERP" value={money(total('erp'))} />
          <Tile label="Closing Balance" value={money(total('closing'))} note="ERP + cheques issued + receipts in bank − remitted − payments in bank" />
          <Tile label="Banks that tie out" value={`${formatIndianNumber(kpi.tie)} of ${formatIndianNumber(banks.length)}`} tone="good"
            note="Control total is 0.00" />
          <Tile label="Need a look" value={formatIndianNumber(kpi.look)} tone={kpi.look > 0 ? 'warn' : 'good'}
            note={`${formatIndianNumber(kpi.differ)} differ · ${formatIndianNumber(kpi.erpOnly)} ERP side only · ${formatIndianNumber(kpi.none)} not linked`} />
        </div>

        {dash.has_company ? (
          <p className="text-xs text-ink-dim">
            <b className="text-ink">Company-wide reco</b>: one workbook for the whole company with the Dashboard, every bank's status,
            and every open item behind each column (cheques not cleared, receipts remitted, receipts and payments in bank not
            in ERP), bank by bank, with totals that tie to the Dashboard.
          </p>
        ) : (
          <p className="text-xs text-ink-dim">This Dashboard was made before the company-wide reco existed: run the reconciliation again to get it.</p>
        )}

        <DashboardTable banks={banks} asOf={dash.cutoff} />

        {bankFiles.length > 1 && (
          <div className="flex flex-col gap-2">
            <p className="text-xs font-semibold text-ink-dim">Workbook of each bank (from the run you just made)</p>
            <div className="flex flex-wrap gap-2" aria-label="Each bank's workbook">
              {bankFiles.map((f) => (
                <button key={f.index} type="button"
                  className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border bg-surface px-3 text-xs font-semibold text-ink hover:border-accent/40 hover:text-accent"
                  onClick={() => download(apiUrl(`${BASE}/download/${mine!.jobId}?file=${f.index}`), f.name)}>
                  <Download className="h-3.5 w-3.5" /> {f.bank}
                </button>
              ))}
            </div>
          </div>
        )}
      </GlassCard>

      <GlassCard padding="lg" className="flex flex-col gap-3">
        <div>
          <h3 className="font-display text-lg font-semibold text-ink">Bank-wise summary</h3>
          <p className="text-sm text-ink-dim">Open a bank to see its statement check, control totals and what is still open.</p>
        </div>
        {banks.map((b) => <BankSummary key={b.id} bank={b} />)}
      </GlassCard>
    </div>
  )
}

function Tile({ label, value, note, tone }: { label: string; value: string; note?: string; tone?: 'good' | 'warn' }) {
  const color = tone === 'good' ? 'text-emerald-600 dark:text-emerald-400' : tone === 'warn' ? 'text-amber-700 dark:text-amber-400' : 'text-ink'
  return (
    <div className="subpanel p-4">
      <p className="text-xs font-semibold text-ink-dim">{label}</p>
      <p className={`mt-1 font-mono text-lg font-semibold tabular-nums ${color}`}>{value}</p>
      {note && <p className="mt-0.5 text-xs leading-4 text-ink-faint">{note}</p>}
    </div>
  )
}
