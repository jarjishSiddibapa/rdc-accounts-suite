import type { ReactNode } from 'react'
import { CheckCircle2, MinusCircle, RefreshCw, XCircle } from 'lucide-react'
import { ErrorBanner } from '@/components/ErrorBanner'
import { ApiError } from '@/lib/api'
import { PUBLIC_ISSUE_MESSAGE } from '@/lib/error-visibility'

export const BASE = '/tools/invoice-booking-tracker'

export interface Status {
  enabled: boolean
  portal_configured: boolean
  mail_configured: boolean
  scheduled_email_enabled: boolean
  scheduled_email_time: string
  last_total_pending: number | null
  last_checked_at: string | null
  last_check_status: string | null
  last_error: string | null
  last_scheduled_sent_date: string | null
}

export interface Settings extends Status {
  version: number
  login_url: string
  username: string
  password_configured: boolean
  session_configured: boolean
  login_timeout_seconds: number
  sender_email: string
  sender_app_password_configured: boolean
  mail_to: string[]
  mail_cc: string[]
  subject_template: string
  body_template: string
  signature: string
}

export interface TrackerResultRow {
  id?: number
  location: string
  responsible_person: string
  queue_label?: string
  pending_for_approval?: number
  submitted_to_accounts?: number
  locked?: number
  pending: number
  records_scanned: number
  pages_scanned: number
}

export interface CheckResult {
  check_id?: number | null
  total_pending?: number
  total_records_scanned?: number
  total_pages_scanned?: number
  rows?: TrackerResultRow[]
  attempts?: number
  skipped?: boolean
  message?: string
}

export interface Page<T> { total: number; items: T[] }

export type FlashMessage = { ok: boolean; text: string } | null

/** Administrators see what the server said; everyone else sees the usual support message. */
export function errorText(error: unknown, isAdmin: boolean): string {
  return isAdmin && error instanceof ApiError ? error.message : PUBLIC_ISSUE_MESSAGE
}

export const formatIsoDmy = (iso?: string | null) => (iso ? iso.split('-').reverse().join('-') : '')

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return <label className="flex min-w-0 flex-col gap-1.5 text-sm"><span className="font-medium text-ink-dim">{label}</span>{children}{hint && <span className="text-xs leading-5 text-ink-faint">{hint}</span>}</label>
}

export function Flash({ message }: { message: FlashMessage }) {
  if (!message) return null
  if (!message.ok) return <ErrorBanner className="whitespace-pre-wrap break-words">{message.text}</ErrorBanner>
  return <p role="status" className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-600">{message.text}</p>
}

export function Badge({ status }: { status: string }) {
  const good = status === 'success' || status === 'sent'
  const waiting = status === 'pending' || status === 'sending'
  const skipped = status === 'skipped'
  const tone = good ? 'bg-emerald-500/10 text-emerald-600' : waiting || skipped ? 'bg-amber-500/10 text-amber-600' : 'bg-red-500/10 text-red-500'
  const Icon = good ? CheckCircle2 : waiting ? RefreshCw : skipped ? MinusCircle : XCircle
  return <span className={`inline-flex items-center gap-1.5 rounded-lg px-2 py-1 text-xs font-semibold capitalize ${tone}`}><Icon className="h-3.5 w-3.5" />{status}</span>
}
