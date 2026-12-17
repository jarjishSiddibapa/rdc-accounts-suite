import { useState } from 'react'
import { MailCheck } from 'lucide-react'
import { AppShell } from '@/components/AppShell'
import { GlassCard } from '@/components/GlassCard'
import {
  CREDITOR_MAIL_FIXES, CREDITOR_MAPPING_CONFIGS, CREDITOR_UNMAPPED_TEXT, CreditorMappingSection,
} from '@/components/CreditorMappings'
import { ReportMail } from '@/components/ReportMail'
import { segmentClass } from '@/utils/segment'

const BASE = '/tools/creditors-reports-auto-mailer'

export default function CreditorsReportsAutoMailer() {
  const [activeTable, setActiveTable] = useState(0)

  return (
    <AppShell title="Creditors Reports Auto Mailer">
      <div className="flex flex-col gap-6">
        <GlassCard padding="lg" className="flex flex-col gap-4">
          <div className="flex items-center gap-4">
            <span className="icon-tile grid h-12 w-12 shrink-0 place-items-center rounded-xl">
              <MailCheck className="h-5 w-5" />
            </span>
            <div className="min-w-0">
              <p className="text-sm font-semibold text-accent">Accounts &middot; Creditors</p>
              <h2 className="mt-1.5 font-display text-xl font-semibold tracking-[-0.025em] text-ink">
                Creditors Reports Auto Mailer
              </h2>
              <p className="mt-1 text-sm leading-6 text-ink-dim">
                Mails the creditors reports together: Unaccounted Transactions, Pending MRN, Uninvoiced Expense POs,
                the Loans &amp; Advance, IOCL, TDS Report and the Payables Ageing Report, all read straight from the
                ERP. Set up as many mail schedules as you need, each with its own reports, cut-off month, timing,
                recipients, wording and send history, or send by hand with a preview first. The cut-off month applies
                to the first three; Loans &amp; Advance is always up to last month, and the Ageing is as on the day
                the mail is built. Reading the payables takes several minutes.
              </p>
            </div>
          </div>
        </GlassCard>

        <ReportMail
          base={BASE}
          reportName="the Creditors Reports"
          showUnmapped
          unmappedText={CREDITOR_UNMAPPED_TEXT}
          mappingFixes={CREDITOR_MAIL_FIXES}
          unmappedHint="Map each value above and preview again, or preview anyway - those rows have a blank Location or Accounts Incharge."
        />

        <GlassCard padding="lg" className="flex flex-col gap-5">
          <div>
            <h2 className="font-display text-lg font-semibold text-ink">Mapping tables</h2>
            <p className="text-sm text-ink-dim">
              The same tables Unaccounted Transactions and the Loans &amp; Advance report use: an entry saved here
              counts in all of them.
            </p>
          </div>

          <div className="flex flex-wrap gap-2">
            {CREDITOR_MAPPING_CONFIGS.map((config, index) => (
              <button
                key={config.key}
                onClick={() => setActiveTable(index)}
                className={segmentClass(activeTable === index)}
              >
                {config.title}
              </button>
            ))}
          </div>

          <CreditorMappingSection
            key={CREDITOR_MAPPING_CONFIGS[activeTable].key}
            config={CREDITOR_MAPPING_CONFIGS[activeTable]}
            base={BASE}
          />
        </GlassCard>
      </div>
    </AppShell>
  )
}
