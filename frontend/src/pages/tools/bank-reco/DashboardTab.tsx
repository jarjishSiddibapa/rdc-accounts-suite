import { LoadingNotice } from '@/components/LoadingNotice'
import { useMemo } from 'react'
import { Archive, Building2, Download, FileSpreadsheet, History, LayoutDashboard, Play } from 'lucide-react'
import { GlassCard } from '@/components/GlassCard'
import { Button } from '@/components/Button'
import { apiUrl } from '@/lib/api'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import { DashboardTable } from './DashboardTable'
import { BankSummary } from './BankSummary'
import type { DashboardListItem, StoredDashboard } from './types'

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

/** "01 Dec 2026 to 09 Dec 2026" or "As on 09 Dec 2026". */
function period(d: { from_date: string | null; cutoff: string }): string {
  return `${d.from_date ? `${formatIndianDate(d.from_date)} to ` : 'As on '}${formatIndianDate(d.cutoff)}`
}

/**
 * Every reconciliation that was run is kept: the newest is shown first, and any earlier one can be opened from the
 * list (a later run never replaces an earlier one). Each run offers the company-wide reco, the Dashboard alone, every
 * bank's own workbook and the zip of all of them.
 */
export function DashboardTab({ list, selectedId, onSelect, dash, loading, error, onRun }: {
  list: DashboardListItem[]; selectedId: number | null; onSelect: (id: number) => void
  dash: StoredDashboard | null; loading: boolean; error: string | null; onRun: () => void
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
    return <GlassCard padding="lg"><LoadingNotice detail="Loading the reconciliations…" /></GlassCard>
  }
  if (!dash) {
    return (
      <GlassCard padding="lg" className="flex flex-col items-start gap-4" data-testid="dashboard-empty">
        <span className="icon-tile grid h-12 w-12 place-items-center rounded-xl"><LayoutDashboard className="h-5 w-5" /></span>
        <div>
          <h3 className="font-display text-lg font-semibold text-ink">No reconciliation yet</h3>
          <p className="mt-1 text-sm text-ink-dim">{error ?? 'Nobody has run the reconciliation yet. Every reconciliation that is run is kept here for everyone to see.'}</p>
        </div>
        <Button icon={<Play className="h-4 w-4" />} onClick={onRun}>Run a reconciliation</Button>
      </GlassCard>
    )
  }

  // a server not yet restarted onto the kept-runs backend sends no file list: use its /dashboard/last downloads
  const oldServer = dash.files === undefined
  const url = (file: string) => oldServer
    ? apiUrl(`${BASE}/dashboard/last/${file === 'company' ? 'company' : 'download'}`)
    : apiUrl(`${BASE}/dashboards/${dash.id}/download?file=${encodeURIComponent(file)}`)
  const kept = (kind: string) => (dash.files ?? []).find((f) => f.kind === kind)
  const bankFiles = (dash.files ?? []).filter((f) => f.kind === 'bank' && f.bank_id !== null)
  // a bank with no ERP side (no GL code, or its ERP fetch failed) is on the Dashboard only, with no workbook of its own
  const noBook = bankFiles.length > 0 ? banks.filter((b) => !bankFiles.some((f) => f.bank_id === b.id)).map((b) => b.name) : []
  const zip = kept('zip')
  const total = (k: 'erp' | 'closing') => banks.reduce((a, b) => a + (b.figures?.[k] ?? 0), 0)
  const fileName = kept('dashboard')?.name ?? `RDC Bank Reco Dashboard - cut-off ${dash.cutoff}.xlsx`
  const companyName = kept('company')?.name ?? `RDC Bank Reco - Company-wide - cut-off ${dash.cutoff}.xlsx`
  const newest = list.length > 0 && list[0].id === dash.id

  return (
    <div className="flex flex-col gap-6" data-testid="bank-reco-result">
      {list.length > 1 && (
        <GlassCard padding="lg" className="flex flex-col gap-3">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-accent" />
            <h3 className="font-display text-base font-semibold text-ink">Kept reconciliations</h3>
          </div>
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-xs text-ink-dim">Every run is kept; choose one to see its Dashboard and download its workbooks.</span>
            <select className="field-control w-full max-w-2xl" value={selectedId ?? dash.id} aria-label="Kept reconciliation"
              onChange={(e) => onSelect(Number(e.target.value))} data-testid="kept-runs">
              {list.map((d) => (
                <option key={d.id} value={d.id}>
                  {period(d)} · {d.bank_count} bank{d.bank_count === 1 ? '' : 's'} · {stamp(d.created_at)}{d.created_by_name ? ` by ${d.created_by_name}` : ''}
                </option>
              ))}
            </select>
          </label>
        </GlassCard>
      )}

      <GlassCard padding="lg" className="flex flex-col gap-5">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
          <div className="min-w-0">
            <p className="text-sm font-semibold text-accent">{newest ? 'Latest reconciliation' : 'Earlier reconciliation'}</p>
            <h3 className="mt-1 font-display text-xl font-semibold text-ink">{period(dash)}</h3>
            <p className="mt-1 text-sm text-ink-dim" data-testid="dashboard-generated">
              Generated {stamp(dash.created_at)}{dash.created_by_name ? ` by ${dash.created_by_name}` : ''} · {formatIndianNumber(banks.length)} bank{banks.length === 1 ? '' : 's'}
            </p>
          </div>
          <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
            {dash.has_company && (
              <Button icon={<Building2 className="h-4 w-4" />} onClick={() => download(url('company'), companyName)}>
                Company-wide reco (Excel)
              </Button>
            )}
            <Button variant={dash.has_company ? 'secondary' : 'primary'} icon={<FileSpreadsheet className="h-4 w-4" />}
              onClick={() => download(url('dashboard'), fileName)}>
              Dashboard only (Excel)
            </Button>
            {zip && (
              <Button variant="secondary" icon={<Archive className="h-4 w-4" />} onClick={() => download(url('zip'), zip.name)}>
                All workbooks (zip)
              </Button>
            )}
            <Button variant="secondary" icon={<Play className="h-4 w-4" />} onClick={onRun}>New reconciliation</Button>
          </div>
        </div>

        <div className="flex flex-col gap-2">
          <p className="text-xs font-semibold text-ink-dim">Bank-wise reco: each bank's own workbook</p>
          {bankFiles.length > 0 ? (
            <div className="flex flex-wrap gap-2" aria-label="Each bank's workbook" data-testid="bank-files">
              {bankFiles.map((f) => (
                <button key={f.bank_id} type="button"
                  className="inline-flex min-h-9 items-center gap-1.5 rounded-lg border border-border bg-surface px-3 text-xs font-semibold text-ink hover:border-accent/40 hover:text-accent"
                  onClick={() => download(url(`bank-${f.bank_id}`), f.name)}>
                  <Download className="h-3.5 w-3.5" /> {f.bank}
                </button>
              ))}
            </div>
          ) : null}
          {bankFiles.length > 0 && noBook.length > 0 ? (
            <p className="text-xs text-ink-dim" data-testid="no-workbook">
              No workbook for {noBook.join(', ')}: no ERP side in this run (no ERP GL code, or the ERP could not be read; see the bank's note below), so {noBook.length === 1 ? 'it is' : 'they are'} on the Dashboard only.
            </p>
          ) : bankFiles.length > 0 || oldServer ? null : (
            <p className="text-xs text-ink-dim">The bank workbooks of this run were not kept (runs before 11 Dec 2026 kept only the Dashboard and the company-wide reco). Run the period again to get them.</p>
          )}
        </div>

        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Tile tint="sky" label="Balance as per ERP" value={money(total('erp'))} />
          <Tile tint="pink" label="Closing Balance" value={money(total('closing'))} note="ERP + cheques issued + receipts in bank − remitted − payments in bank" />
          <Tile tint="mint" label="Banks that tie out" value={`${formatIndianNumber(kpi.tie)} of ${formatIndianNumber(banks.length)}`}
            note="Control total is 0.00" />
          <Tile tint="peach" label="Need a look" value={formatIndianNumber(kpi.look)}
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

function Tile({ label, value, note, tint }: { label: string; value: string; note?: string; tint: 'sky' | 'mint' | 'peach' | 'pink' }) {
  return (
    <div className={`subpanel tint-${tint} p-4`}>
      <p className="tint-label text-sm font-semibold">{label}</p>
      <p className="mt-1 font-mono text-xl font-bold tabular-nums text-ink">{value}</p>
      {note && <p className="mt-1 text-xs text-ink-dim">{note}</p>}
    </div>
  )
}
