/** What each invoice and receipt tool prints on the receipt printer, in that tool's own words. */
import type { ReceiptContent, ReceiptRow } from '@/components/ReceiptPrinter'
import { formatIndianDate, formatIndianDateTime, formatIndianNumber } from '@/lib/regional'

const n = (value: number | undefined | null) => formatIndianNumber(value ?? 0)
const printedAt = (): ReceiptRow => ({ label: 'Printed', value: formatIndianDateTime(new Date()) })
const plural = (count: number, word: string) => (count === 1 ? word : `${word}s`)

export function dmsReceipt(list: { name: string; count: number; mode: 'invoice' | 'vendor' | 'mixed' } | null) {
  const word = list?.mode === 'vendor' ? 'vendor' : list?.mode === 'mixed' ? 'row' : 'invoice'
  return (result?: {
    counts: Record<string, number>; files: number; total: number; download_name: string
  } | null): ReceiptContent => ({
    title: 'DMS invoice download',
    note: list?.name,
    amountLabel: plural(list?.count ?? 0, word[0].toUpperCase() + word.slice(1)),
    amount: list ? n(list.count) : '—',
    working: 'Fetching invoices from the DMS',
    done: 'Invoices ready to download',
    paper: result ? {
      heading: 'RDC DMS invoices',
      subheading: list?.name,
      rows: Object.entries(result.counts).map(([label, count]) => ({
        label,
        value: n(count),
        tone: label === 'Downloaded' ? 'good' : /not found|failed/i.test(label) ? 'bad' : 'warn',
      })),
      total: { label: 'Files saved', value: n(result.files) },
      details: [{ label: `${word[0].toUpperCase()}${word.slice(1)}s asked`, value: n(result.total) }, printedAt()],
      footer: 'DMS invoice downloader',
    } : undefined,
  })
}

const SALES_LABELS: Record<string, string> = {
  Yes: 'Ready', 'Check - see remarks': 'To check', No: 'Not made', 'Incomplete - do not send': 'Incomplete',
}

export function salesReceipt(start: string, end: string, listed: number | undefined) {
  const period = start && end ? `${formatIndianDate(start)} to ${formatIndianDate(end)}` : undefined
  return (result?: {
    selected: number; left_out: number; counts: Record<string, number>; size_mb: number
  } | null): ReceiptContent => ({
    title: 'Sales invoices',
    note: period,
    amountLabel: result ? 'Chosen' : 'In the list',
    amount: result ? n(result.selected) : listed ? n(listed) : '—',
    working: 'Making your invoices',
    done: 'Invoices ready to download',
    paper: result ? {
      heading: 'RDC sales invoices',
      subheading: period,
      rows: [
        ...Object.entries(result.counts).map(([label, count]): ReceiptRow => ({
          label: SALES_LABELS[label] ?? label,
          value: n(count),
          tone: label === 'Yes' ? 'good' : label.startsWith('Check') ? 'warn' : 'bad',
        })),
        { label: 'Left out', value: n(result.left_out) },
      ],
      total: { label: 'Invoices chosen', value: n(result.selected) },
      details: [{ label: 'Zip size', value: `${result.size_mb} MB` }, printedAt()],
      footer: 'Sales invoices',
    } : undefined,
  })
}

export function unappliedReceipt(result?: {
  needs_mapping_fix: boolean; as_on_date?: string; total_input_rows: number
  unidentified_removed_count: number; main_row_count: number; advance_row_count: number
} | null): ReceiptContent {
  const ready = result && !result.needs_mapping_fix
  return {
    title: 'Unapplied receipts',
    note: result?.as_on_date ? `As on ${formatIndianDate(result.as_on_date)}` : 'Customer receipts not yet applied',
    amountLabel: 'Receipt rows',
    amount: result ? n(result.total_input_rows) : '—',
    working: 'Matching receipts to customers',
    done: result?.needs_mapping_fix ? 'A mapping is needed before the report' : 'Report ready',
    paper: ready ? {
      heading: 'RDC unapplied receipts',
      subheading: result.as_on_date ? `As on ${formatIndianDate(result.as_on_date)}` : undefined,
      rows: [
        { label: 'Rows read', value: n(result.total_input_rows) },
        { label: 'Unidentified removed', value: n(result.unidentified_removed_count), tone: 'warn' },
        { label: 'Advance of customers', value: n(result.advance_row_count), tone: 'good' },
      ],
      total: { label: 'Main report rows', value: n(result.main_row_count) },
      details: [printedAt()],
      footer: 'Unapplied receipts',
    } : undefined,
  }
}

export function untaggedReceipt(result?: {
  needs_mapping_fix: boolean; as_on_date?: string; total_rows: number
  untagged_ageing_row_count?: number; untagged_summary_row_count?: number
  below_1k_ageing_row_count?: number; below_1k_summary_row_count?: number
} | null): ReceiptContent {
  const ready = result && !result.needs_mapping_fix
  return {
    title: 'Untagged invoices',
    note: result?.as_on_date ? `As on ${formatIndianDate(result.as_on_date)}` : 'Invoices in the ageing with no tag',
    amountLabel: 'Ageing rows',
    amount: result ? n(result.total_rows) : '—',
    working: 'Sorting the ageing invoices',
    done: result?.needs_mapping_fix ? 'A mapping is needed before the report' : 'Report ready',
    paper: ready ? {
      heading: 'RDC untagged invoices',
      subheading: result.as_on_date ? `As on ${formatIndianDate(result.as_on_date)}` : undefined,
      rows: [
        { label: 'Rows in ageing', value: n(result.total_rows) },
        { label: 'Untagged locations', value: n(result.untagged_summary_row_count) },
        { label: 'Below 1k ageing rows', value: n(result.below_1k_ageing_row_count) },
        { label: 'Below 1k locations', value: n(result.below_1k_summary_row_count) },
      ],
      total: { label: 'Untagged rows', value: n(result.untagged_ageing_row_count) },
      details: [printedAt()],
      footer: 'Untagged invoices',
    } : undefined,
  }
}

export function gstReceipt(result?: { total: number; found: number; blank: number; download_name: string } | null): ReceiptContent {
  return {
    title: 'GST invoice numbers',
    note: 'Adding the GST invoice number to each row',
    amountLabel: 'Rows',
    amount: result ? n(result.total) : '—',
    working: 'Looking up GST invoice numbers',
    done: 'File ready to download',
    paper: result ? {
      heading: 'RDC GST invoice numbers',
      rows: [
        { label: 'GST number found', value: n(result.found), tone: 'good' },
        { label: 'Left blank', value: n(result.blank), tone: result.blank ? 'warn' : undefined },
      ],
      total: { label: 'Rows checked', value: n(result.total) },
      details: [{ label: 'File', value: result.download_name }, printedAt()],
      footer: 'GST invoice adder',
    } : undefined,
  }
}

export function trackerReceipt(result?: {
  total_pending?: number; total_pages_scanned?: number; skipped?: boolean
  rows?: { location: string; pending: number }[]
} | null): ReceiptContent {
  const ready = result && !result.skipped
  const places = new Map<string, number>()
  for (const row of result?.rows ?? []) places.set(row.location, (places.get(row.location) ?? 0) + (row.pending || 0))
  const sorted = [...places].filter(([, pending]) => pending > 0).sort((a, b) => b[1] - a[1])
  const rest = sorted.slice(6).reduce((sum, [, pending]) => sum + pending, 0)
  return {
    title: 'Invoice booking check',
    note: 'Invoices waiting in the Oracle queues',
    amountLabel: 'Pending',
    amount: ready ? n(result.total_pending) : '—',
    working: 'Reading the Oracle queues',
    done: result?.skipped ? 'Another check is already running' : 'Check finished',
    paper: ready ? {
      heading: 'RDC invoice bookings',
      subheading: 'Pending by location',
      rows: [
        ...sorted.slice(0, 6).map(([location, pending]): ReceiptRow => ({ label: location, value: n(pending) })),
        ...(rest ? [{ label: `${sorted.length - 6} more locations`, value: n(rest) }] : []),
        ...(sorted.length ? [] : [{ label: 'Nothing pending', value: '✓', tone: 'good' as const }]),
      ],
      total: { label: 'Pending invoices', value: n(result.total_pending) },
      details: [{ label: 'Pages read', value: n(result.total_pages_scanned) }, printedAt()],
      footer: 'Invoice booking tracker',
    } : undefined,
  }
}
