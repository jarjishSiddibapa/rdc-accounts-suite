export interface Bank {
  id: number; name: string; gl_code: string; erp_account: string; layout: string; layout_name: string
  is_active: boolean; sort_order: number; notes: string
}
export interface Layout { key: string; name: string }
export interface BanksReply { banks: Bank[]; layouts: Layout[]; can_manage: boolean }

export interface Gap { from: string; to: string; difference: number }
/** What is stored for a bank (all of it, or the part inside a report's period). */
export interface Coverage {
  first: string; last: string; lines: number; uploads: number; credits: number | null; debits: number | null
  opening: number | null; closing: number | null; gaps: Gap[]; gap_count: number
}
export interface CoverageReply { total: Record<string, Coverage>; period: Record<string, Coverage> }
export interface StatementUpload {
  id: number; bank_id: number; filename: string; first: string | null; last: string | null; opening: number | null
  closing: number | null; credits: number; debits: number; proves: boolean; proof_difference: number; lines: number
  added_lines: number; already_stored_lines: number; warnings: string[]; uploaded_at: string
}
export interface UploadReply { upload: StatementUpload; coverage: Coverage | null }

export interface Figures {
  erp: number; negotiable: number; remitted: number; bank_receipts: number | null; bank_payments: number | null
  closing: number; statement: number | null; control: number | null
}
interface Side {
  bank_total: number; erp_reconciled: number; erp_outstanding: number; not_in_erp: number; previous_month: number
  difference: number
}
export interface ControlTotals { lines: number; tagged: number; ok: boolean; credits: Side; debits: Side }
export interface BankResult {
  id: number; name: string; gl_code: string; erp_account: string; status: string; note: string; warnings: string[]
  figures: Figures | null; statement_closing: number | null; workbook: string | null
  statement: { file: string; layout: string; first: string | null; last: string | null; opening: number | null
    closing: number | null; credits: number; debits: number; proves: boolean; proof_difference: number; lines: number } | null
  control: ControlTotals | null; unmatched: [string, number, number][] | null; matching: Record<string, number> | null
}
export interface RunFile { name: string; path: string; kind: 'bank' | 'dashboard' | 'zip'; bank: string }
export interface RunResult {
  download_filename: string; dashboard_filename: string; cutoff: string; from_date: string | null
  files: RunFile[]; banks: BankResult[]
}
