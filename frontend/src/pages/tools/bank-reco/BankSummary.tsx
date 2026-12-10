import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import type { BankResult } from './types'

const money = (v: number | null | undefined) =>
  v === null || v === undefined ? '' : formatIndianNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

/** One bank's part of the run: status, statement proof, control totals and what is left open. */
export function BankSummary({ bank }: { bank: BankResult }) {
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
        {bank.manual_closing !== null && bank.manual_closing !== undefined && !bank.statement && (
          <p className="text-ink-dim">No bank statement: the closing balance typed in ({money(bank.manual_closing)}) is used as the Balance as per Bank Statement.</p>
        )}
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
