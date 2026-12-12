import type { ReactNode } from 'react'
import { CheckCircle2, XCircle } from 'lucide-react'
import { motion, useReducedMotion } from 'motion/react'
import { ScrambleText } from '@/components/ScrambleText'
import { cn } from '@/utils/cn'

export interface ReceiptRow {
  label: string
  value: string | number
  tone?: 'good' | 'warn' | 'bad'
}

export interface ReceiptPaper {
  /** e.g. "DMS INVOICE DOWNLOAD" */
  heading: string
  /** e.g. the list's file name or the period */
  subheading?: string
  rows: ReceiptRow[]
  total: ReceiptRow
  /** Small lines under the total, such as the file name and time. */
  details?: ReceiptRow[]
  footer?: string
}

export interface ReceiptContent {
  /** The machine's screen while it works, e.g. title "DMS invoices", note "From your Excel list". */
  title: string
  note?: string
  amountLabel: string
  amount: string
  /** Shown while working when the job gives no phase of its own. */
  working: string
  done: string
  /** The printout, made once the job has finished. */
  paper?: ReceiptPaper
}

export type PrinterStage = 'processing' | 'printing' | 'complete' | 'failed'

// The paper comes out a line at a time, the way a till roll feeds.
const FEED = ['-100%', '-88%', '-88%', '-72%', '-72%', '-55%', '-55%', '-38%', '-38%', '-22%', '-22%', '-9%', '-9%', '0%']
const FEED_TIMES = [0, 0.08, 0.13, 0.22, 0.27, 0.37, 0.42, 0.52, 0.57, 0.67, 0.72, 0.84, 0.89, 1]
const FEED_SECONDS = 2.2
const TONE = { good: 'text-emerald-700', warn: 'text-amber-700', bad: 'text-red-700' }

function Line({ row, strong }: { row: ReceiptRow; strong?: boolean }) {
  return (
    <div className={cn('flex items-baseline justify-between gap-3', strong && 'text-[0.95rem] font-bold uppercase')}>
      <span className="min-w-0 truncate">{row.label}</span>
      <span className={cn('shrink-0 text-right font-semibold tabular-nums', row.tone && TONE[row.tone])}>{row.value}</span>
    </div>
  )
}

/**
 * A little till that shows a job at work and then prints its summary. Purely a picture of the
 * result: every figure on the paper is passed in from the job that ran.
 */
export function ReceiptPrinter({ content, stage, status, action }: {
  content: ReceiptContent
  stage: PrinterStage
  /** The job's current phase. */
  status?: string
  action?: ReactNode
}) {
  const reduced = useReducedMotion()
  const paper = content.paper
  const out = (stage === 'printing' || stage === 'complete') && !!paper
  const line = stage === 'complete' ? content.done : stage === 'printing' ? 'Printing your summary' : status || content.working

  return (
    <section aria-label={`${content.title} summary printer`} className="receipt-printer mx-auto flex w-full max-w-sm flex-col items-center">
      <div className="receipt-machine relative z-10 w-full">
        <div className="mb-2 flex h-7 items-center justify-between gap-2 px-1">
          <span aria-hidden="true" className="flex gap-1.5">
            <i className={cn('receipt-led', stage === 'failed' ? 'bg-red-400' : 'bg-emerald-400', stage === 'processing' && 'receipt-led-busy')} />
            <i className="receipt-led bg-white/20" />
          </span>
          {action}
        </div>
        <div className="receipt-screen">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="truncate text-sm font-semibold text-white">{content.title}</p>
              {content.note && <p className="truncate text-xs text-white/60">{content.note}</p>}
            </div>
            <div className="shrink-0 text-right">
              <p className="text-xs text-white/60">{content.amountLabel}</p>
              <p className="text-lg font-bold tabular-nums text-white">{content.amount}</p>
            </div>
          </div>
          <p className="mt-3 flex items-center gap-2 text-xs text-white/80" role="status">
            {stage === 'complete' ? <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
              : stage === 'failed' ? <XCircle className="h-4 w-4 shrink-0 text-red-400" />
              : <span aria-hidden="true" className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-white/25 border-t-white motion-reduce:animate-none" />}
            <ScrambleText text={line} className="min-w-0 truncate" />
          </p>
        </div>
        <div aria-hidden="true" className="receipt-slot" />
      </div>
      {out && (
        <div className="receipt-mouth -mt-3 w-full overflow-hidden px-6">
          <motion.article
            aria-label="Printed summary"
            className="receipt-paper"
            initial={reduced ? false : { y: '-100%' }}
            animate={reduced ? { y: 0 } : { y: FEED }}
            transition={{ duration: FEED_SECONDS, times: FEED_TIMES, ease: 'linear' }}
          >
            <p className="text-center text-sm font-bold uppercase tracking-wide">{paper.heading}</p>
            {paper.subheading && <p className="truncate text-center text-[0.7rem] opacity-70">{paper.subheading}</p>}
            <hr />
            <div className="flex flex-col gap-1">
              {paper.rows.map((row) => <Line key={row.label} row={row} />)}
            </div>
            <hr />
            <Line row={paper.total} strong />
            {paper.details && paper.details.length > 0 && (
              <>
                <hr />
                <div className="flex flex-col gap-1 text-[0.7rem]">
                  {paper.details.map((row) => <Line key={row.label} row={row} />)}
                </div>
              </>
            )}
            <div aria-hidden="true" className="receipt-barcode" />
            <p className="text-center text-[0.68rem] uppercase tracking-[0.2em] opacity-70">{paper.footer ?? 'RDC Accounts Suite'}</p>
          </motion.article>
        </div>
      )}
    </section>
  )
}

export const PRINT_MS = FEED_SECONDS * 1000
