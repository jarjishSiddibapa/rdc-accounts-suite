const MONTHS = ['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec']

/** "2026-07" for a month written as the reports write it ("Jul-26" or "Jul-2026"); '' when it is not one. */
export function periodMonth(label: string): string {
  const match = /^([A-Za-z]{3})[- ](\d{2}|\d{4})$/.exec(label.trim())
  const month = match ? MONTHS.indexOf(match[1].toLowerCase()) + 1 : 0
  if (!match || !month) return ''
  const year = match[2].length === 2 ? `20${match[2]}` : match[2]
  return `${year}-${String(month).padStart(2, '0')}`
}

/** Whether a month of a report is later than the cut-off month ("YYYY-MM"; '' is no cut-off). */
export function afterCutoff(label: string, cutoff: string): boolean {
  const month = periodMonth(label)
  return cutoff !== '' && month !== '' && month > cutoff
}
