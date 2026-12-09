import { useState } from 'react'
import { Plus, Save } from 'lucide-react'
import { Button } from '@/components/Button'
import { ErrorBanner } from '@/components/ErrorBanner'
import { GlassCard } from '@/components/GlassCard'
import { get, post, put } from '@/lib/api'
import { formatIndianNumber } from '@/lib/regional'
import { Field, message } from '../hsbc/parts'
import type { Bank, Layout } from './types'

const BASE = '/tools/bank-reco'

interface ErpBank { id: number; num: string; name: string; bank: string; gl_code: string }
interface Draft { name: string; gl_code: string; erp_account: string; layout: string; is_active: boolean; notes: string }

const toDraft = (b: Bank): Draft => ({ name: b.name, gl_code: b.gl_code, erp_account: b.erp_account, layout: b.layout, is_active: b.is_active, notes: b.notes })
const EMPTY: Draft = { name: '', gl_code: '', erp_account: '', layout: 'generic', is_active: true, notes: '' }

/** Admin only: add and edit the banks, activate / deactivate them, and pick up other ERP bank accounts. */
export function ManageBanks({ banks, layouts, onChanged }: { banks: Bank[]; layouts: Layout[]; onChanged: () => void }) {
  const [drafts, setDrafts] = useState<Record<number, Draft>>({})
  const [adding, setAdding] = useState<Draft>(EMPTY)
  const [busy, setBusy] = useState<number | 'new' | 'erp' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [erpList, setErpList] = useState<ErpBank[] | null>(null)
  const [picked, setPicked] = useState<Set<string>>(new Set())
  const [notice, setNotice] = useState<string | null>(null)

  const draftOf = (b: Bank) => drafts[b.id] ?? toDraft(b)
  const patch = (b: Bank, p: Partial<Draft>) => setDrafts((d) => ({ ...d, [b.id]: { ...draftOf(b), ...p } }))
  const dirty = (b: Bank) => drafts[b.id] !== undefined && JSON.stringify(drafts[b.id]) !== JSON.stringify(toDraft(b))

  async function save(b: Bank) {
    setBusy(b.id); setError(null); setNotice(null)
    try {
      await put(`${BASE}/banks/${b.id}`, draftOf(b))
      setDrafts((d) => { const n = { ...d }; delete n[b.id]; return n })
      setNotice(`${draftOf(b).name} saved.`)
      onChanged()
    } catch (err) {
      setError(message(err, 'The bank could not be saved.'))
    } finally {
      setBusy(null)
    }
  }

  async function add() {
    setBusy('new'); setError(null); setNotice(null)
    try {
      await post(`${BASE}/banks`, adding)
      setNotice(`${adding.name} added.`)
      setAdding(EMPTY)
      onChanged()
    } catch (err) {
      setError(message(err, 'The bank could not be added.'))
    } finally {
      setBusy(null)
    }
  }

  async function loadErp() {
    setBusy('erp'); setError(null); setNotice(null)
    try {
      const r = await get<{ accounts: ErpBank[] }>(`${BASE}/erp-banks`)
      setErpList(r.accounts)
      setPicked(new Set())
      if (!r.accounts.length) setNotice('Every ERP bank account is already on the list.')
    } catch (err) {
      setError(message(err, 'The ERP bank accounts could not be read.'))
    } finally {
      setBusy(null)
    }
  }

  async function addErp() {
    setBusy('erp'); setError(null); setNotice(null)
    try {
      const r = await post<{ added: string[] }>(`${BASE}/banks/add-erp`, { gl_codes: [...picked] })
      setNotice(`${formatIndianNumber(r.added.length)} bank(s) added as inactive: ${r.added.join(', ')}. Set their statement layout and activate them below.`)
      setErpList(null)
      onChanged()
    } catch (err) {
      setError(message(err, 'The ERP bank accounts could not be added.'))
    } finally {
      setBusy(null)
    }
  }

  const layoutSelect = (value: string, onChange: (v: string) => void, label: string) => (
    <select className="field-control w-full" value={value} aria-label={label} onChange={(e) => onChange(e.target.value)}>
      {layouts.map((l) => <option key={l.key} value={l.key}>{l.name}</option>)}
    </select>
  )

  return (
    <GlassCard padding="lg" className="flex flex-col gap-5" data-testid="bank-reco-manage">
      <div>
        <h3 className="font-display text-lg font-semibold text-ink">Manage banks</h3>
        <p className="text-sm text-ink-dim">
          Only active banks are in the company-wide report. The ERP GL code (the 5th part of the cash account) finds the bank's
          ERP account; fill in the ERP bank account number only when one GL code has several accounts. The layout tells the app
          how to read that bank's statement.
        </p>
      </div>
      {error && <ErrorBanner>{error}</ErrorBanner>}
      {notice && <p className="text-sm text-emerald-600 dark:text-emerald-400" role="status">{notice}</p>}

      <div className="overflow-x-auto rounded-xl border border-border">
        <table className="w-full min-w-[900px] text-left text-sm">
          <thead className="bg-bg-soft text-xs text-ink-dim">
            <tr><th className="px-3 py-2">Active</th><th className="px-3 py-2">Bank name</th><th className="px-3 py-2">ERP GL code</th>
              <th className="px-3 py-2">ERP bank account (optional)</th><th className="px-3 py-2">Statement layout</th><th className="px-3 py-2" /></tr>
          </thead>
          <tbody>
            {banks.map((b) => {
              const d = draftOf(b)
              return (
                <tr key={b.id} className="border-t border-border align-top">
                  <td className="px-3 py-2">
                    <input type="checkbox" className="h-4 w-4 accent-accent" checked={d.is_active} aria-label={`${b.name} active`}
                      onChange={(e) => patch(b, { is_active: e.target.checked })} />
                  </td>
                  <td className="px-3 py-2"><input className="field-control w-full" value={d.name} aria-label={`${b.name} name`} maxLength={120}
                    onChange={(e) => patch(b, { name: e.target.value })} /></td>
                  <td className="px-3 py-2"><input className="field-control w-full" value={d.gl_code} aria-label={`${b.name} ERP GL code`} maxLength={40}
                    onChange={(e) => patch(b, { gl_code: e.target.value })} /></td>
                  <td className="px-3 py-2"><input className="field-control w-full" value={d.erp_account} aria-label={`${b.name} ERP bank account`} maxLength={80}
                    onChange={(e) => patch(b, { erp_account: e.target.value })} /></td>
                  <td className="px-3 py-2">{layoutSelect(d.layout, (v) => patch(b, { layout: v }), `${b.name} statement layout`)}</td>
                  <td className="px-3 py-2">
                    <Button variant="secondary" icon={<Save className="h-4 w-4" />} disabled={!dirty(b) || busy !== null}
                      loading={busy === b.id} onClick={() => void save(b)}>Save</Button>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      <div className="flex flex-col gap-3 rounded-xl border border-border p-4">
        <h4 className="text-sm font-semibold text-ink">Add a bank</h4>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <Field label="Bank name"><input className="field-control w-full" value={adding.name} maxLength={120}
            onChange={(e) => setAdding({ ...adding, name: e.target.value })} aria-label="New bank name" /></Field>
          <Field label="ERP GL code"><input className="field-control w-full" value={adding.gl_code} maxLength={40}
            onChange={(e) => setAdding({ ...adding, gl_code: e.target.value })} aria-label="New bank ERP GL code" /></Field>
          <Field label="ERP bank account (optional)"><input className="field-control w-full" value={adding.erp_account} maxLength={80}
            onChange={(e) => setAdding({ ...adding, erp_account: e.target.value })} aria-label="New bank ERP bank account" /></Field>
          <Field label="Statement layout">{layoutSelect(adding.layout, (v) => setAdding({ ...adding, layout: v }), 'New bank statement layout')}</Field>
        </div>
        <label className="flex items-center gap-3 text-sm font-medium text-ink">
          <input type="checkbox" className="h-4 w-4 accent-accent" checked={adding.is_active}
            onChange={(e) => setAdding({ ...adding, is_active: e.target.checked })} /> Active
        </label>
        <div><Button icon={<Plus className="h-4 w-4" />} disabled={!adding.name.trim() || busy !== null} loading={busy === 'new'}
          onClick={() => void add()}>Add the bank</Button></div>
      </div>

      <div className="flex flex-col gap-3 rounded-xl border border-border p-4">
        <h4 className="text-sm font-semibold text-ink">Other ERP bank accounts</h4>
        <p className="text-sm text-ink-dim">Reads the ERP's bank accounts that are not on this list. The ones you tick join the list as inactive banks.</p>
        <div><Button variant="secondary" disabled={busy !== null} loading={busy === 'erp' && !erpList} onClick={() => void loadErp()}>
          Find other ERP bank accounts</Button></div>
        {erpList && erpList.length > 0 && (
          <>
            <ul className="flex flex-col gap-1.5">
              {erpList.map((r) => (
                <li key={r.gl_code}>
                  <label className="flex items-center gap-3 text-sm text-ink">
                    <input type="checkbox" className="h-4 w-4 accent-accent" checked={picked.has(r.gl_code)}
                      onChange={(e) => setPicked((p) => { const n = new Set(p); if (e.target.checked) n.add(r.gl_code); else n.delete(r.gl_code); return n })} />
                    <span>{r.bank || r.name} <span className="text-ink-faint">— GL {r.gl_code}, account {r.num}</span></span>
                  </label>
                </li>
              ))}
            </ul>
            <div><Button disabled={picked.size === 0 || busy !== null} loading={busy === 'erp'} onClick={() => void addErp()}>
              Add the {picked.size} ticked as inactive</Button></div>
          </>
        )}
      </div>
    </GlassCard>
  )
}
