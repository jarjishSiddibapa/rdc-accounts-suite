import { useEffect, useState } from 'react'
import { CreatableCombobox } from '@/components/CreatableCombobox'
import { get } from '@/lib/api'

/** The ledger has a single operating unit, so the ERP programs' Reporting Level and Context cannot change anything. */
export const REPORTING_LEVEL = 'Unaccounted Transactions: reporting level is the ledger, RDC Concrete (India).'

const loaded = new Map<string, Promise<string[]>>()

function organizations(base: string): Promise<string[]> {
  let request = loaded.get(base)
  if (!request) {
    request = get<{ organizations: string[] }>(`${base}/erp/organizations`).then((res) => res.organizations)
    request.catch(() => loaded.delete(base))
    loaded.set(base, request)
  }
  return request
}

/** The Organization Name parameter of the ERP's Uninvoiced Expense PO program; empty is every organization. */
export function OrganizationPicker({
  base,
  value,
  onChange,
  disabled,
}: {
  base: string
  value: string
  onChange: (value: string) => void
  disabled?: boolean
}) {
  const [names, setNames] = useState<string[] | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    let live = true
    organizations(base)
      .then((list) => {
        if (live) setNames(list)
      })
      .catch(() => {
        if (live) setFailed(true)
      })
    return () => {
      live = false
    }
  }, [base])

  const unknown = value.trim() !== '' && names !== null && names.length > 0 && !names.includes(value)

  return (
    <div className="flex max-w-md flex-col gap-1.5 text-sm">
      <span className="font-medium text-ink-dim">Expense PO: organization</span>
      <CreatableCombobox
        value={value}
        options={names ?? []}
        onChange={onChange}
        disabled={disabled}
        showAllOnOpen
        placeholder="All organizations"
        ariaLabel="Expense PO organization"
        suggestionLabel="Organizations in the ERP"
      />
      <span className={unknown ? 'text-xs text-amber-700' : 'text-xs text-ink-faint'}>
        {unknown
          ? 'No organization has exactly this name. Choose one from the list, or clear the box for all of them.'
          : failed
            ? 'The list could not be read from the ERP. Leave this empty for all organizations.'
            : value
              ? 'Only this organization. Clear the box for all of them.'
              : 'Empty: every organization.'}
      </span>
    </div>
  )
}
