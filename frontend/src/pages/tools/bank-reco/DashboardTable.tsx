import { Fragment } from 'react'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import type { BankResult } from './types'

const money = (v: number | null | undefined) =>
  v === null || v === undefined ? '' : formatIndianNumber(v, { minimumFractionDigits: 2, maximumFractionDigits: 2 })

const HEADS = ['Bank Name', 'ERP GL code', 'As of Date', 'Balance as per ERP', 'Chq Issued but not clear / Negotiable',
  'Receipts Remitted', 'Receipts In Bank not in ERP', 'Payments in Bank not in ERP', 'Closing Balance',
  'Balance as per Bank Statement', 'Control total']

type Key = 'erp' | 'negotiable' | 'remitted' | 'bank_receipts' | 'bank_payments' | 'closing' | 'statement' | 'control'
const COLS: Key[] = ['erp', 'negotiable', 'remitted', 'bank_receipts', 'bank_payments', 'closing', 'statement', 'control']

/** The Dashboard of the workbook (Dashboard.xlsx's columns): one row per bank, a Total row, and what the Control total says. */
export function DashboardTable({ banks, asOf }: { banks: BankResult[]; asOf: string }) {
  const sum = (k: Key) => banks.reduce((a, b) => a + (b.figures?.[k] ?? 0), 0)
  const controlled = banks.filter((b) => b.figures?.control !== null && b.figures?.control !== undefined)
  const totalControl = controlled.reduce((a, b) => a + (b.figures?.control ?? 0), 0)
  const ctlClass = (v: number | null | undefined) =>
    v === null || v === undefined ? '' : Math.abs(v) < 0.005 ? 'text-emerald-600 dark:text-emerald-400' : 'text-red-600 dark:text-red-400'
  return (
    <div className="overflow-x-auto rounded-xl border border-border" data-testid="bank-reco-dashboard">
      <table className="w-full min-w-[960px] text-left text-xs">
        <thead className="bg-bg-soft text-xs text-ink-dim">
          <tr>{HEADS.map((h, i) => <th key={h} className={`px-2 py-2 align-bottom ${i > 2 ? 'text-right' : ''}`}>{h}</th>)}</tr>
        </thead>
        <tbody>
          {banks.map((b) => (
            <Fragment key={b.id}>
              <tr className={`border-t border-border align-top ${b.note ? 'border-b-0' : ''}`}>
                <td className="px-2 py-2 font-medium text-ink">{b.name}</td>
                <td className="px-2 py-2 text-ink-dim">{b.gl_code}</td>
                <td className="whitespace-nowrap px-2 py-2 text-ink-dim">{formatIndianDate(asOf)}</td>
                {COLS.map((k) => {
                  const v = k === 'statement' && !b.figures ? b.statement_closing : b.figures?.[k]
                  return (
                    <td key={k} className={`whitespace-nowrap px-2 py-2 text-right font-mono tabular-nums ${k === 'control' ? `font-semibold ${ctlClass(b.figures?.control)}` : 'text-ink'}`}>
                      {money(v)}
                      {k === 'statement' && b.manual_closing !== null && b.manual_closing !== undefined && v !== null && v !== undefined && (
                        <span className="block text-[10px] font-normal text-ink-faint">typed in</span>
                      )}
                    </td>
                  )
                })}
              </tr>
              {b.note && (
                <tr><td colSpan={11} className="px-2 pb-2 text-xs text-amber-700 dark:text-amber-400">{b.note}</td></tr>
              )}
            </Fragment>
          ))}
          <tr className="border-t-2 border-border bg-bg-soft font-semibold">
            <td className="px-2 py-2 text-ink">Total</td><td /><td />
            {COLS.map((k) => (
              <td key={k} className={`whitespace-nowrap px-2 py-2 text-right font-mono tabular-nums ${k === 'control' ? ctlClass(totalControl) : 'text-ink'}`}>
                {k === 'control' ? (controlled.length ? money(totalControl) : '') : money(sum(k))}
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  )
}
