import { GlassCard } from '@/components/GlassCard'
import { formatIndianDateTime, formatIndianNumber } from '@/lib/regional'
import { formatIsoDmy, type CheckResult } from './shared'

export interface LatestTracker extends CheckResult {
  available: boolean
  previous_date?: string
  previous_by_location?: Record<string, number | null> | null
  check_id: number | null
  trigger: string | null
  checked_at: string | null
}

const count = (value: number | null | undefined) => (value == null ? '—' : formatIndianNumber(value))

export function LatestTable({ latest }: { latest: LatestTracker | null }) {
  const rows = latest?.available ? latest.rows ?? [] : []
  const sum = (pick: (row: (typeof rows)[number]) => number | undefined) => rows.reduce((total, row) => total + (pick(row) ?? 0), 0)
  const previous = latest?.previous_by_location

  return (
    <GlassCard padding="lg" className="flex flex-col gap-4">
      <div className="flex flex-col justify-between gap-1 sm:flex-row sm:items-end">
        <h2 className="font-display text-xl font-semibold text-ink">Latest tracker</h2>
        {rows.length > 0 && latest?.checked_at && (
          <p className="text-xs text-ink-faint">Updated {formatIndianDateTime(latest.checked_at)} · <span className="capitalize">{latest.trigger}</span> check</p>
        )}
      </div>
      {rows.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border px-4 py-8 text-center">
          <p className="font-medium text-ink">No completed tracker yet.</p>
          <p className="mt-1 text-sm text-ink-dim">It appears here after the first successful check.</p>
        </div>
      ) : (
        <>
          <div className="table-shell">
            <table className="w-full min-w-[56rem] text-left text-sm">
              <thead>
                <tr className="border-b border-border text-xs text-ink-faint">
                  <th className="px-3 py-3">Location</th>
                  <th className="px-3 py-3">Responsible person</th>
                  <th className="px-3 py-3 text-right">Pending for approval</th>
                  <th className="px-3 py-3 text-right">Submitted to accounts</th>
                  <th className="px-3 py-3 text-right">Total pending</th>
                  <th className="px-3 py-3 text-right">3 days ago ({formatIsoDmy(latest?.previous_date)})</th>
                  <th className="px-3 py-3 text-right">Locked</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={`${latest?.check_id}-${row.id ?? row.location}`} className="border-b border-border/60">
                    <td className="px-3 py-3 font-semibold text-ink">{row.location}</td>
                    <td className="px-3 py-3 text-ink-dim">{row.responsible_person}</td>
                    <td className="px-3 py-3 text-right tabular-nums text-ink-dim">{count(row.pending_for_approval)}</td>
                    <td className="px-3 py-3 text-right tabular-nums text-ink-dim">{count(row.submitted_to_accounts)}</td>
                    <td className="px-3 py-3 text-right font-semibold tabular-nums text-ink">{count(row.pending)}</td>
                    <td className="px-3 py-3 text-right tabular-nums text-ink-dim">{previous?.[row.location] == null ? 'N/A' : formatIndianNumber(previous[row.location] as number)}</td>
                    <td className="px-3 py-3 text-right tabular-nums text-ink-faint">{count(row.locked)}</td>
                  </tr>
                ))}
              </tbody>
              <tfoot>
                <tr className="bg-accent/5 font-semibold text-ink">
                  <td colSpan={2} className="px-3 py-3">Grand total</td>
                  <td className="px-3 py-3 text-right tabular-nums">{formatIndianNumber(sum((row) => row.pending_for_approval))}</td>
                  <td className="px-3 py-3 text-right tabular-nums">{formatIndianNumber(sum((row) => row.submitted_to_accounts))}</td>
                  <td className="px-3 py-3 text-right tabular-nums text-accent">{formatIndianNumber(latest?.total_pending ?? sum((row) => row.pending))}</td>
                  <td className="px-3 py-3 text-right tabular-nums text-ink-dim">{previous == null ? 'N/A' : formatIndianNumber(sum((row) => previous[row.location] ?? 0))}</td>
                  <td className="px-3 py-3 text-right tabular-nums text-ink-faint">{formatIndianNumber(sum((row) => row.locked))}</td>
                </tr>
              </tfoot>
            </table>
          </div>
          <p className="text-xs leading-5 text-ink-faint">Counts only “Pending for approval” and “Submitted to accounts” invoices. Locked invoices (open for editing by another DMS user) are left out until released.</p>
        </>
      )}
    </GlassCard>
  )
}
