import { MonthYearPicker } from '@/components/TemporalPicker'
import { getIndianMonthInputValue } from '@/lib/regional'

/** The last month a report holds: everything up to and including it. Empty includes every month. */
export function CutoffMonth({
  value,
  onChange,
  disabled,
}: {
  value: string
  onChange: (value: string) => void
  disabled?: boolean
}) {
  return (
    <div className="flex flex-col gap-1.5 text-sm">
      <span className="font-medium text-ink-dim">Cut-off month (optional)</span>
      <div className="flex flex-wrap items-center gap-3">
        <MonthYearPicker
          value={value}
          max={getIndianMonthInputValue()}
          onValueChange={onChange}
          disabled={disabled}
          aria-label="Cut-off month"
          className="max-w-56"
        />
        {value && (
          <button
            type="button"
            onClick={() => onChange('')}
            disabled={disabled}
            className="text-sm font-medium text-accent hover:underline disabled:opacity-50"
          >
            Clear
          </button>
        )}
      </div>
      <span className="text-xs text-ink-faint">
        {value
          ? 'Months up to and including this one go into the report; later months are left out.'
          : 'Empty: every month goes in, except the ones you untick.'}
      </span>
    </div>
  )
}
