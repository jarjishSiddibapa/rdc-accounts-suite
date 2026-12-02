/** Types and small helpers of the Sales Invoices page (the server's answers are described in routers/sales_invoices.py). */

export const BASE = '/tools/sales-invoices'

export interface PictureStatus { label: string; required: boolean; present: boolean }

export interface CustomerListState {
  count: number
  last_success_at: string | null
  last_error: string | null
  running: boolean
  due: boolean
}

/** Who makes the PDF pages: this program draws them (no Word needed), or Microsoft Word does (the desktop app's way). */
export type PdfMaker = 'drawn' | 'word'

export interface Status {
  assets: Record<string, PictureStatus>
  assets_ready: boolean
  is_admin: boolean
  customers: CustomerListState
  max_invoices: number
  max_invoices_word: number
  word: { available: boolean; reason: string }
  max_matches: number
  today: string
  max_period_months: number
  month_start: string
  default_start: string
}

export interface Suggestion { code: string; name: string; active: boolean }

/** One entry of the customer box: a name (pattern) typed by hand, or one customer picked from the suggestions. */
export type Chip =
  | { kind: 'name'; text: string }
  | { kind: 'customer'; code: string; name: string }

export interface UploadedList {
  token: string
  name: string
  sheet: string
  sheets: string[]
  count: number
  repeats: { row: number; gst: string; why: string }[]
  repeat_count: number
}

export interface Preview {
  selected: number
  by_reason: Record<string, number>
  customers: { code: string; name: string; invoices: number }[]
  customer_count: number
  names: Record<string, number>
  no_match: string[]
  left_out: { row: number | null; gst: string; invoice_no: string; why: string }[]
  left_out_count: number
  sample: { gst: string; invoice_no: string; date: string | null; customer: string; selected_by: string }[]
  too_many: boolean
  max_invoices?: number
}

export interface RunResult {
  output_path: string
  report_path: string
  download_name: string
  report_name: string
  selected: number
  left_out: number
  counts: Record<string, number>
  size_mb: number
  pdf_maker?: PdfMaker
}

export interface Selection {
  numbers: string[]
  codes: string[]
  names: string[]
  list_token: string | null
  sheet: string | null
  pdf_maker: PdfMaker
  start: string
  end: string
}

/** Entries typed or pasted: one per line, or separated by commas, semicolons or tabs. */
export function splitEntries(text: string, commas = true): string[] {
  const seen = new Set<string>()
  const out: string[] = []
  for (const part of text.split(commas ? /[\n\r,;\t]+/ : /[\n\r;\t]+/)) {
    const value = part.trim()
    if (value && !seen.has(value.toLowerCase())) {
      seen.add(value.toLowerCase())
      out.push(value)
    }
  }
  return out
}

export function selectionOf(input: {
  numbersText: string; codesText: string; chips: Chip[]; list: UploadedList | null; pdfMaker: PdfMaker; start: string; end: string
}): Selection {
  const codes = splitEntries(input.codesText)
  for (const chip of input.chips) if (chip.kind === 'customer' && !codes.includes(chip.code)) codes.push(chip.code)
  return {
    numbers: splitEntries(input.numbersText),
    codes,
    names: input.chips.flatMap((chip) => (chip.kind === 'name' ? [chip.text] : [])),
    list_token: input.list?.token ?? null,
    sheet: input.list?.sheet ?? null,
    pdf_maker: input.pdfMaker,
    start: input.start,
    end: input.end,
  }
}

export function isEmptySelection(selection: Selection): boolean {
  return !selection.numbers.length && !selection.codes.length && !selection.names.length && !selection.list_token
}

const pad = (n: number) => String(n).padStart(2, '0')
export const iso = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`

/** Latest To date allowed for a From date: six calendar months later, minus a day (same rule as the server). */
export function lastAllowedEnd(start: string, months: number): string {
  const [y, m, d] = start.split('-').map(Number)
  const index = m - 1 + months
  const year = y + Math.floor(index / 12)
  const month = index % 12
  const day = Math.min(d, new Date(year, month + 1, 0).getDate())
  return iso(new Date(year, month, day - 1))
}

/** The period shortcuts of the desktop app, from the server's idea of today. */
export function periods(today: string): { label: string; start: string; end: string }[] {
  const t = new Date(`${today}T00:00:00`)
  const thisMonth = new Date(t.getFullYear(), t.getMonth(), 1)
  const lastMonthStart = new Date(t.getFullYear(), t.getMonth() - 1, 1)
  const lastMonthEnd = new Date(t.getFullYear(), t.getMonth(), 0)
  const thirty = new Date(t)
  thirty.setDate(thirty.getDate() - 30)
  return [
    { label: 'This month', start: iso(thisMonth), end: today },
    { label: 'Last month', start: iso(lastMonthStart), end: iso(lastMonthEnd) },
    { label: 'Last 30 days', start: iso(thirty), end: today },
  ]
}

export const REASON_LABELS: Record<string, string> = {
  'Invoice number': 'by invoice number',
  'Customer code': 'by customer code',
  'Customer name': 'by customer name',
}
