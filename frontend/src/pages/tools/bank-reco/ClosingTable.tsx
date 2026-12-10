import { AlertTriangle, CheckCircle2, CircleDashed } from 'lucide-react'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import type { Bank, CoverageReply } from './types'

const ISO = /^\d{4}-\d{2}-\d{2}$/
const money = (v: number | null | undefined) =>
  v === null || v === undefined ? '' : formatIndianNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })
const day = (v: string | null | undefined) => (v ? formatIndianDate(v) : '')

/** The closing balance typed in: a number (commas, ₹ and spaces allowed), empty (nothing typed) or 'bad'. */
export function parseClosing(text: string): number | null | 'bad' {
  const t = text.replace(/[,\s₹]/g, '').replace(/^\((.*)\)$/, '-$1')
  if (t === '') return null
  if (!/^-?\d+(\.\d{1,2})?$/.test(t)) return 'bad'
  const n = Number(t)
  return Number.isFinite(n) && Math.abs(n) < 1e13 ? n : 'bad'
}

/**
 * Step "Statements and closing balances" of a run: for each bank of the run, whether a stored statement covers the period
 * and, for a bank without one, a box for its closing balance. The statement's closing balance is used first; the typed one
 * only when there is no statement. Files are added on the Bank statements tab.
 */
export function ClosingTable({ banks, cov, cutoff, closing, onClosing, disabled, onOpenStatements }: {
  banks: Bank[]; cov: CoverageReply | null; cutoff: string; closing: Record<number, string>
  onClosing: (id: number, text: string) => void; disabled: boolean; onOpenStatements: (id: number) => void
}) {
  if (banks.length === 0) return <p className="text-sm text-ink-dim">Choose the banks first.</p>
  return (
    <div className="table-shell" data-testid="closing-table">
      <table className="w-full min-w-[720px] text-left text-sm">
        <thead className="bg-bg-soft text-xs text-ink-dim">
          <tr>
            <th className="px-3 py-2 font-semibold">Bank</th>
            <th className="px-3 py-2 font-semibold">Bank statement for this period</th>
            <th className="px-3 py-2 font-semibold">Closing balance <span className="font-normal text-ink-faint">(optional)</span></th>
          </tr>
        </thead>
        <tbody>
          {banks.map((b) => {
            const p = cov?.period[String(b.id)]
            const has = !!p && p.lines > 0
            const typed = parseClosing(closing[b.id] ?? '')
            const early = has && ISO.test(cutoff) && p.last < cutoff
            return (
              <tr key={b.id} className="border-t border-border align-top" data-testid={`closing-row-${b.id}`}>
                <td className="px-3 py-3">
                  <p className="font-semibold text-ink">{b.name}</p>
                  <p className="text-xs text-ink-faint">{b.gl_code ? `GL ${b.gl_code}` : 'not linked to an ERP account'}</p>
                </td>
                <td className="px-3 py-3 text-xs leading-5">
                  {!cov ? <span className="text-ink-faint">Checking…</span> : has ? (
                    <>
                      <p className="flex items-center gap-1.5 font-semibold text-emerald-600 dark:text-emerald-400">
                        <CheckCircle2 className="h-4 w-4 shrink-0" /> Stored: {formatIndianNumber(p.lines)} lines
                      </p>
                      <p className="text-ink-dim">{day(p.first)} to {day(p.last)}</p>
                      {early && (
                        <p className="flex items-start gap-1 text-amber-700 dark:text-amber-400">
                          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> Ends before the cut-off {day(cutoff)}: its closing balance is that of {day(p.last)}.
                        </p>
                      )}
                      {p.gap_count > 0 && (
                        <p className="flex items-start gap-1 text-amber-700 dark:text-amber-400">
                          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> Lines may be missing in {formatIndianNumber(p.gap_count)} place{p.gap_count === 1 ? '' : 's'}.
                        </p>
                      )}
                    </>
                  ) : (
                    <>
                      <p className="flex items-center gap-1.5 font-semibold text-ink-dim"><CircleDashed className="h-4 w-4 shrink-0" /> No statement stored</p>
                      <p className="text-ink-faint">Only the ERP side is reconciled.</p>
                    </>
                  )}
                  <button type="button" className="mt-1 font-semibold text-accent hover:underline" disabled={disabled}
                    onClick={() => onOpenStatements(b.id)}>
                    {has ? 'View or add statements' : 'Upload statements'}
                  </button>
                </td>
                <td className="px-3 py-3">
                  {has ? (
                    <div>
                      <p className="font-mono text-sm font-semibold tabular-nums text-ink">{money(p.closing)}</p>
                      <p className="text-xs text-ink-faint">taken from the statement</p>
                    </div>
                  ) : (
                    <div className="flex flex-col gap-1">
                      <input type="text" inputMode="decimal" autoComplete="off" disabled={disabled}
                        className={`field-control w-full max-w-[13rem] text-right font-mono tabular-nums ${typed === 'bad' ? 'border-red-500' : ''}`}
                        placeholder="Type it, if you have it" value={closing[b.id] ?? ''}
                        aria-label={`Closing balance of ${b.name} (optional)`} aria-invalid={typed === 'bad'}
                        onChange={(e) => onClosing(b.id, e.target.value)} />
                      {typed === 'bad'
                        ? <p className="text-xs text-red-600 dark:text-red-400" role="alert">Type a number, like 12,34,567.50</p>
                        : <p className="text-xs text-ink-faint">Used as the Balance as per Bank Statement.</p>}
                    </div>
                  )}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
