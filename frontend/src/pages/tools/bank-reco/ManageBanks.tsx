import { useCallback, useEffect, useMemo, useState } from 'react'
import { Pencil, Plus, RefreshCw } from 'lucide-react'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { GlassCard } from '@/components/GlassCard'
import { SearchBox } from '@/components/SearchBox'
import { get, post, put } from '@/lib/api'
import { formatIndianNumber } from '@/lib/regional'
import { cn } from '@/utils/cn'
import { Field, message } from '../hsbc/parts'
import type { Bank, Layout } from './types'

const BASE = '/tools/bank-reco'

interface ErpBank { id: number; num: string; name: string; bank: string; gl_code: string }
interface Draft { name: string; gl_code: string; erp_account: string; layout: string; is_active: boolean; notes: string }

const toDraft = (b: Bank): Draft => ({ name: b.name, gl_code: b.gl_code, erp_account: b.erp_account, layout: b.layout, is_active: b.is_active, notes: b.notes })
const EMPTY: Draft = { name: '', gl_code: '', erp_account: '', layout: 'generic', is_active: true, notes: '' }
const erpName = (r: ErpBank) => (r.bank || r.name || r.num).trim()

/** An on/off switch that saves at once. */
function Switch({ on, label, disabled, onChange }: { on: boolean; label: string; disabled?: boolean; onChange: (v: boolean) => void }) {
  return (
    <button type="button" role="switch" aria-checked={on} aria-label={label} disabled={disabled} onClick={() => onChange(!on)}
      className={cn('relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:opacity-50', on ? 'bg-accent' : 'bg-border')}>
      <span className={cn('absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all', on ? 'left-[22px]' : 'left-0.5')} />
    </button>
  )
}

/** Admin only: every bank in one list. Switch a bank on to put it in the reports; ERP bank accounts not added yet are listed too. */
export function ManageBanks({ banks, layouts, onChanged }: { banks: Bank[]; layouts: Layout[]; onChanged: () => void }) {
  const [search, setSearch] = useState('')
  const [editing, setEditing] = useState<number | 'new' | null>(null)
  const [draft, setDraft] = useState<Draft>(EMPTY)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [erp, setErp] = useState<ErpBank[] | null>(null)
  const [erpState, setErpState] = useState<'loading' | 'ok' | 'error'>('loading')
  const [erpError, setErpError] = useState('')

  const loadErp = useCallback(async () => {
    setErpState('loading')
    try {
      const r = await get<{ accounts: ErpBank[] }>(`${BASE}/erp-banks`)
      setErp(r.accounts)
      setErpState('ok')
    } catch (err) {
      setErpError(message(err, 'The ERP bank accounts could not be read.'))
      setErpState('error')
    }
  }, [])
  useEffect(() => { void loadErp() }, [loadErp])

  const match = (...parts: string[]) => {
    const q = search.trim().toLowerCase()
    return !q || parts.some((p) => p.toLowerCase().includes(q))
  }
  const on = useMemo(() => banks.filter((b) => b.is_active && match(b.name, b.gl_code, b.erp_account)), [banks, search]) // eslint-disable-line react-hooks/exhaustive-deps
  const off = useMemo(() => banks.filter((b) => !b.is_active && match(b.name, b.gl_code, b.erp_account)), [banks, search]) // eslint-disable-line react-hooks/exhaustive-deps
  const others = useMemo(() => (erp ?? []).filter((r) => match(erpName(r), r.gl_code, r.num)), [erp, search]) // eslint-disable-line react-hooks/exhaustive-deps

  function startEdit(b: Bank) { setEditing(b.id); setDraft(toDraft(b)); setError(null); setNotice(null) }
  function startNew() { setEditing('new'); setDraft(EMPTY); setError(null); setNotice(null) }

  async function save() {
    setBusy('save'); setError(null); setNotice(null)
    try {
      if (editing === 'new') await post(`${BASE}/banks`, draft)
      else await put(`${BASE}/banks/${editing}`, draft)
      setNotice(`${draft.name} ${editing === 'new' ? 'added' : 'saved'}.`)
      setEditing(null)
      onChanged()
    } catch (err) {
      setError(message(err, 'The bank could not be saved.'))
    } finally {
      setBusy(null)
    }
  }

  async function setActive(b: Bank, active: boolean) {
    setBusy(`bank-${b.id}`); setError(null); setNotice(null)
    try {
      await put(`${BASE}/banks/${b.id}`, { ...toDraft(b), is_active: active })
      setNotice(active ? `${b.name} is now in the reports.` : `${b.name} is switched off: it is left out of the reports.`)
      onChanged()
    } catch (err) {
      setError(message(err, 'The bank could not be changed.'))
    } finally {
      setBusy(null)
    }
  }

  async function addFromErp(r: ErpBank) {
    setBusy(`erp-${r.gl_code}`); setError(null); setNotice(null)
    try {
      const res = await post<{ added: string[] }>(`${BASE}/banks/add-erp`, { gl_codes: [r.gl_code], activate: true })
      setErp((list) => (list ?? []).filter((x) => x.gl_code !== r.gl_code))
      setNotice(`${res.added.join(', ') || erpName(r)} added and switched on. It reads statements as "Any other bank"; use Edit if it needs another layout.`)
      onChanged()
    } catch (err) {
      setError(message(err, 'The bank could not be added.'))
    } finally {
      setBusy(null)
    }
  }

  const form = (
    <div className="flex flex-col gap-3 rounded-xl border border-border bg-bg-soft p-4" data-testid="bank-form">
      <h4 className="text-sm font-semibold text-ink">{editing === 'new' ? 'Add a bank' : `Edit ${toName(banks, editing)}`}</h4>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Bank name"><input className="field-control w-full" value={draft.name} maxLength={120} aria-label="Bank name"
          onChange={(e) => setDraft({ ...draft, name: e.target.value })} /></Field>
        <Field label="ERP GL code" note="The 5th part of the bank's cash account, e.g. 120104.">
          <input className="field-control w-full" value={draft.gl_code} maxLength={40} aria-label="ERP GL code"
            onChange={(e) => setDraft({ ...draft, gl_code: e.target.value })} /></Field>
        <Field label="ERP bank account (only if one GL code has several accounts)">
          <input className="field-control w-full" value={draft.erp_account} maxLength={80} aria-label="ERP bank account"
            onChange={(e) => setDraft({ ...draft, erp_account: e.target.value })} /></Field>
        <Field label="How to read its statement">
          <select className="field-control w-full" value={draft.layout} aria-label="Statement layout"
            onChange={(e) => setDraft({ ...draft, layout: e.target.value })}>
            {layouts.map((l) => <option key={l.key} value={l.key}>{l.name}</option>)}
          </select></Field>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button disabled={!draft.name.trim() || busy !== null} loading={busy === 'save'} onClick={() => void save()}>
          {editing === 'new' ? 'Add the bank' : 'Save'}</Button>
        <Button variant="secondary" disabled={busy !== null} onClick={() => setEditing(null)}>Cancel</Button>
      </div>
    </div>
  )

  const bankRow = (b: Bank) => (
    <li key={b.id} className="flex flex-col gap-3 py-3" data-testid={`bank-row-${b.id}`}>
      <div className="flex flex-wrap items-center gap-3">
        <div className="min-w-0 basis-full sm:basis-0 sm:flex-1">
          <p className="font-medium text-ink">{b.name}</p>
          <p className="text-xs text-ink-dim">
            {b.gl_code ? `GL ${b.gl_code}` : <span className="text-amber-700 dark:text-amber-400">No ERP GL code yet: use Edit to set it</span>}
            {b.erp_account ? ` · account ${b.erp_account}` : ''} · {b.layout_name}
          </p>
        </div>
        <div className="flex items-center gap-3">
          <Button variant="secondary" className="!w-auto" icon={<Pencil className="h-4 w-4" />} disabled={busy !== null} onClick={() => startEdit(b)}
            aria-label={`Edit ${b.name}`}>Edit</Button>
          <label className="flex items-center gap-2 text-sm text-ink-dim">
            <Switch on={b.is_active} label={`${b.name} in the reports`} disabled={busy !== null} onChange={(v) => void setActive(b, v)} />
            <span className="w-16">{b.is_active ? 'In reports' : 'Off'}</span>
          </label>
        </div>
      </div>
      {editing === b.id && form}
    </li>
  )

  const group = (title: string, hint: string, rows: React.ReactNode[], count: number) => count > 0 && (
    <section className="flex flex-col gap-1">
      <div>
        <h4 className="text-sm font-semibold text-ink">{title} <span className="font-normal text-ink-faint">({formatIndianNumber(count)})</span></h4>
        <p className="text-xs text-ink-dim">{hint}</p>
      </div>
      <ul className="divide-y divide-border">{rows}</ul>
    </section>
  )

  return (
    <GlassCard padding="lg" className="flex min-w-0 flex-col gap-5" data-testid="bank-reco-manage">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <h3 className="font-display text-lg font-semibold text-ink">Banks</h3>
          <p className="text-sm text-ink-dim">
            Every bank account in one list. Switch a bank <b>on</b> to include it in the reports; <b>Add</b> brings a bank account
            from the ERP into the list.
          </p>
        </div>
        <Button variant="secondary" icon={<Plus className="h-4 w-4" />} disabled={busy !== null} onClick={startNew}>Add a bank by hand</Button>
      </div>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {notice && <p className="text-sm text-emerald-600 dark:text-emerald-400" role="status">{notice}</p>}
      {editing === 'new' && form}
      <SearchBox value={search} onChange={setSearch} placeholder="Search by bank name, GL code or account number" aria-label="Search the banks" className="max-w-md" />

      {group('In the reports', 'These are in the company-wide report and in the bank lists.', on.map(bankRow), on.length)}
      {group('Switched off', 'Kept on the list with their statements, but left out of the reports.', off.map(bankRow), off.length)}

      <section className="flex flex-col gap-1" data-testid="erp-banks">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h4 className="text-sm font-semibold text-ink">
              Other bank accounts in the ERP {erpState === 'ok' && <span className="font-normal text-ink-faint">({formatIndianNumber(others.length)})</span>}
            </h4>
            <p className="text-xs text-ink-dim">In the ERP but not on the list yet. <b>Add</b> puts one in the reports straight away.</p>
          </div>
          <Button variant="secondary" icon={<RefreshCw className="h-4 w-4" />} loading={erpState === 'loading'} disabled={busy !== null}
            onClick={() => void loadErp()}>Refresh</Button>
        </div>
        {erpState === 'loading' && !erp && <p className="py-3 text-sm text-ink-dim" role="status">Reading the ERP's bank accounts…</p>}
        {erpState === 'error' && <p className="py-3 text-sm text-red-600 dark:text-red-400" role="alert">{erpError} Use Refresh to try again.</p>}
        {erpState === 'ok' && erp && erp.length === 0 && <p className="py-3 text-sm text-ink-dim">Every ERP bank account is already on the list.</p>}
        {erpState === 'ok' && erp && erp.length > 0 && others.length === 0 && <p className="py-3 text-sm text-ink-dim">No ERP bank account matches your search.</p>}
        {others.length > 0 && (
          <ul className="divide-y divide-border">
            {others.map((r) => (
              <li key={r.gl_code} className="flex flex-wrap items-center gap-3 py-3">
                <div className="min-w-0 basis-full sm:basis-0 sm:flex-1">
                  <p className="font-medium text-ink">{erpName(r)}</p>
                  <p className="text-xs text-ink-dim">GL {r.gl_code} · account {r.num}</p>
                </div>
                <Button className="!w-auto" icon={<Plus className="h-4 w-4" />} disabled={busy !== null} loading={busy === `erp-${r.gl_code}`}
                  aria-label={`Add ${erpName(r)} GL ${r.gl_code}`} onClick={() => void addFromErp(r)}>Add</Button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </GlassCard>
  )
}

function toName(banks: Bank[], id: number | 'new' | null) {
  return banks.find((b) => b.id === id)?.name ?? 'bank'
}
