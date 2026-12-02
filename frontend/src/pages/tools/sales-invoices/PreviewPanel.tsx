import { AlertTriangle } from 'lucide-react'
import { formatIndianDate, formatIndianNumber } from '@/lib/regional'
import { type Preview } from '@/lib/salesInvoices'

/** What a run would make: the customers behind the names, the count, and the entries that give nothing. */
export function PreviewPanel({ preview, max }: { preview: Preview; max: number }) {
  const noMatch = preview.no_match
  return (
    <div className="subpanel flex flex-col gap-4 p-4" data-testid="sales-invoices-preview">
      <p className="text-sm text-ink">
        <span className="text-xl font-bold">{formatIndianNumber(preview.selected)}</span>{' '}
        invoice{preview.selected === 1 ? '' : 's'} in {formatIndianNumber(preview.customer_count)} customer
        {preview.customer_count === 1 ? '' : 's'} would be made
        {Object.keys(preview.by_reason).length > 1 && (
          <span className="text-ink-dim"> ({Object.entries(preview.by_reason).map(([k, v]) => `${formatIndianNumber(v)} ${k.toLowerCase()}`).join(', ')})</span>
        )}
        .
      </p>

      {preview.too_many && (
        <p className="status-banner border-red-500/30 bg-red-500/8 text-red-600 dark:text-red-400">
          <AlertTriangle className="mr-2 inline h-4 w-4" />
          One run takes at most {formatIndianNumber(max)} invoices. Narrow the dates or the customers.
        </p>
      )}

      {Object.keys(preview.names).length > 0 && (
        <div>
          <h4 className="text-xs font-semibold text-ink-dim">Names typed, and how many customers each one matches</h4>
          <ul className="mt-1 flex flex-wrap gap-2">
            {Object.entries(preview.names).map(([name, n]) => (
              <li key={name} className="rounded-lg border border-border bg-bg-soft px-2 py-1 text-xs text-ink">
                {name} <span className="text-ink-faint">→ {formatIndianNumber(n)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {noMatch.length > 0 && (
        <p className="status-banner border-amber-500/30 bg-amber-500/8 text-amber-600 dark:text-amber-400">
          No customer matches: {noMatch.join(', ')}. Check the spelling, or use * (for example <span className="font-mono">*{noMatch[0]}*</span>).
        </p>
      )}

      {preview.customers.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead>
              <tr className="text-xs text-ink-faint">
                <th className="py-1 pr-3 font-semibold">Customer</th>
                <th className="py-1 pr-3 font-semibold">Code</th>
                <th className="py-1 text-right font-semibold">Invoices</th>
              </tr>
            </thead>
            <tbody>
              {preview.customers.map((c) => (
                <tr key={c.code} className="border-t border-border/60">
                  <td className="py-1 pr-3 text-ink">{c.name}</td>
                  <td className="py-1 pr-3 font-mono text-xs text-ink-dim">{c.code}</td>
                  <td className="py-1 text-right tabular-nums text-ink">{formatIndianNumber(c.invoices)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {preview.customer_count > preview.customers.length && (
            <p className="mt-1 text-xs text-ink-faint">
              The first {preview.customers.length} of {formatIndianNumber(preview.customer_count)} customers are shown.
            </p>
          )}
        </div>
      )}

      {preview.sample.length > 0 && (
        <details>
          <summary className="cursor-pointer text-xs font-semibold text-ink-dim">The first {preview.sample.length} invoices</summary>
          <div className="mt-2 overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="text-ink-faint">
                <tr><th className="py-1 pr-3">GST invoice no</th><th className="py-1 pr-3">Date</th><th className="py-1 pr-3">Customer</th><th className="py-1">Chosen</th></tr>
              </thead>
              <tbody>
                {preview.sample.map((r) => (
                  <tr key={r.gst} className="border-t border-border/60">
                    <td className="py-1 pr-3 font-mono text-ink">{r.gst}</td>
                    <td className="py-1 pr-3 text-ink-dim">{r.date ? formatIndianDate(r.date) : ''}</td>
                    <td className="py-1 pr-3 text-ink">{r.customer}</td>
                    <td className="py-1 text-ink-dim">{r.selected_by}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}

      {preview.left_out_count > 0 && (
        <details>
          <summary className="cursor-pointer text-xs font-semibold text-amber-600 dark:text-amber-400">
            {formatIndianNumber(preview.left_out_count)} entr{preview.left_out_count === 1 ? 'y gives' : 'ies give'} no invoice
          </summary>
          <ul className="mt-2 flex flex-col gap-1 text-xs text-ink-dim">
            {preview.left_out.map((r, i) => (
              <li key={i}>{r.gst ? <span className="font-mono text-ink">{r.gst} </span> : null}{r.why}</li>
            ))}
            {preview.left_out_count > preview.left_out.length && <li>… and {formatIndianNumber(preview.left_out_count - preview.left_out.length)} more (all are in the report).</li>}
          </ul>
        </details>
      )}
    </div>
  )
}
