import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ErrorBanner } from '@/components/ErrorBanner'
import { LoadingNotice } from '@/components/LoadingNotice'
import { MailSchedules, SendPanel, type SendChoices } from '@/components/MailSchedules'
import { SendHistoryCard } from '@/components/SendHistoryCard'
import { ApiError, get } from '@/lib/api'
import { segmentClass } from '@/utils/segment'

type Mode = 'hand' | 'schedules'

const MODES: [Mode, string][] = [['hand', 'Send by hand'], ['schedules', 'Automatic schedules']]

type Props = Parameters<typeof MailSchedules>[0] & {
  /** An application's own way of sending by hand (files to upload, a month to pick), in place of the usual one. */
  byHand?: ReactNode
  /** What is worth knowing about this application's schedules, shown above them. */
  schedulesIntro?: ReactNode
}

/**
 * The mail of a report application, the same everywhere: "Send by hand" first, then "Automatic schedules" (as many
 * as are needed, each with its own timing, recipients and wording).
 */
export function ReportMail({ byHand, schedulesIntro, ...schedules }: Props) {
  // a mail-schedule link (?schedule=2, as in the alert mails) opens the schedules
  const [searchParams] = useSearchParams()
  const [mode, setMode] = useState<Mode>(() => (searchParams.has('schedule') ? 'schedules' : 'hand'))

  return (
    <div className="flex flex-col gap-5">
      <div className="segmented-control max-w-full self-start" role="group" aria-label="How to send the mail">
        {MODES.map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setMode(key)}
            className={segmentClass(mode === key, 'sm')}
            aria-pressed={mode === key}
          >
            {label}
          </button>
        ))}
      </div>
      {/* kept in the page while the other view is open, so what was chosen (and a mail being built) stays */}
      <div hidden={mode !== 'hand'}>
        {byHand ?? <SendByHand {...schedules} />}
      </div>
      {mode === 'schedules' && (
        <div className="flex flex-col gap-6">
          {schedulesIntro}
          <MailSchedules {...schedules} />
        </div>
      )}
    </div>
  )
}

/** A mail without a schedule: the same choices a schedule's "Send now" offers, and what was sent this way. */
function SendByHand({ base, reportName, mappingFixes, unmappedHint }: Parameters<typeof MailSchedules>[0]) {
  const [choices, setChoices] = useState<(SendChoices & { report_labels: Record<string, string> | null }) | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [sends, setSends] = useState(0)

  const load = useCallback(async () => {
    try {
      const data = await get<{ choices: SendChoices & { report_labels: Record<string, string> | null } }>(
        `${base}/mail/defaults`)
      setChoices(data.choices)
      setError(null)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not load the mail.')
    }
  }, [base])

  useEffect(() => {
    void load()
  }, [load])

  return (
    <div className="flex flex-col gap-6">
      {error && <ErrorBanner className="whitespace-pre-wrap">{error}</ErrorBanner>}
      {!choices && !error && <LoadingNotice />}
      {choices && (
        <SendPanel
          byHand
          schedule={choices}
          labels={choices.report_labels}
          baseUrl={base}
          reportName={reportName}
          mappingFixes={mappingFixes}
          unmappedHint={unmappedHint}
          onSent={() => setSends((count) => count + 1)}
        />
      )}
      <SendHistoryCard baseUrl={base} title="Mails sent by hand" refreshKey={sends} />
    </div>
  )
}
