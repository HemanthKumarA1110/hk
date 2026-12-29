import { useEffect, useState } from 'react'
import api from '../api'
import HedgeBacktestPanel from '../components/HedgeBacktestPanel'

const STRATEGIES = [
  ['HEDGE-01', 'Bull Call Spread'],
  ['HEDGE-02', 'Bear Put Spread'],
  ['HEDGE-03', 'Iron Condor'],
  ['HEDGE-04', 'Iron Butterfly'],
  ['HEDGE-05', 'Long Straddle'],
  ['HEDGE-06', 'Futures + Protective Option'],
]

function money(value) {
  if (value === null || value === undefined || value === '') return '—'
  const num = Number(value)
  if (Number.isNaN(num)) return '—'
  return `${num < 0 ? '-' : ''}₹${Math.abs(num).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
}

export default function HedgeDeskPage() {
  const [instrument, setInstrument] = useState('nifty50')
  const [desk, setDesk] = useState(null)
  const [error, setError] = useState('')
  const [capital, setCapital] = useState('')
  const [lots, setLots] = useState(1)
  const [placing, setPlacing] = useState(false)
  const [exiting, setExiting] = useState(false)
  const [notice, setNotice] = useState('')

  async function load(next = instrument, lotCount = lots) {
    try {
      const res = await api.post(`/strategies/hedge/${next}/evaluate`, { allow_entry: true, lots: lotCount })
      setDesk(res.data)
      setCapital((current) => (current === '' ? String(res.data?.config?.virtual_capital ?? '') : current))
      setError('')
    } catch (err) {
      setError(err?.response?.data?.detail || 'Hedge desk unavailable')
    }
  }

  useEffect(() => {
    load(instrument, lots)
    const timer = window.setInterval(() => load(instrument, lots), 20000)
    return () => window.clearInterval(timer)
  }, [instrument, lots])

  const config = desk?.config || {}
  const active = desk?.active?.[0]
  const proposal = desk?.proposal

  async function saveCapital() {
    const amount = Number(capital)
    if (!Number.isFinite(amount) || amount <= 0) {
      setNotice('Enter a capital amount greater than zero')
      return
    }
    try {
      await save({ virtual_capital: amount })
      setNotice(`Capital set to ₹${amount.toLocaleString('en-IN')}`)
    } catch (err) {
      setNotice(err?.response?.data?.detail || 'Capital was not saved')
    }
  }

  async function placeManual() {
    if (!proposal?.strategy) return
    setPlacing(true)
    setNotice('')
    try {
      const res = await api.post(`/strategies/hedge/${instrument}/place`, {
        lots: Math.max(1, Number(lots) || 1),
        strategy: proposal.strategy,
      })
      if (res.data?.ok === false) {
        setNotice(res.data.reason || 'Order was not placed')
      } else {
        setNotice(`${proposal.name} placed`)
      }
      await load(instrument, lots)
    } catch (err) {
      setNotice(err?.response?.data?.detail || 'Order was not placed')
    } finally {
      setPlacing(false)
    }
  }

  async function emergencyExit() {
    if (!window.confirm('Close this hedge now at the market?')) return
    setExiting(true)
    setNotice('')
    try {
      const res = await api.post(`/strategies/hedge/${instrument}/exit`)
      if (res.data?.ok === false) {
        setNotice(res.data.reason || 'Exit was not filled')
      } else {
        setNotice('Emergency exit sent')
      }
      await load(instrument, lots)
    } catch (err) {
      setNotice(err?.response?.data?.detail || 'Exit was not filled')
    } finally {
      setExiting(false)
    }
  }

  async function save(patch) {
    await api.put(`/strategies/hedge/${instrument}/config`, patch)
    await load(instrument)
  }

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs uppercase tracking-widest text-sky-300">Options and futures hedge</p>
          <h2 className="text-2xl font-bold">Nifty and Bank Nifty structures</h2>
          <p className="text-sm text-slate-400">Paper and live use the header switch. Auto entry stays off until you enable it.</p>
        </div>
        <div className="flex gap-2">
          {['nifty50', 'banknifty'].map((key) => (
            <button
              key={key}
              type="button"
              onClick={() => setInstrument(key)}
              className={`rounded-lg px-3 py-2 text-sm ${instrument === key ? 'bg-sky-600' : 'border border-slate-700'}`}
            >
              {key === 'nifty50' ? 'Nifty 50' : 'Bank Nifty'}
            </button>
          ))}
        </div>
      </header>
      {error && <p className="text-sm text-rose-300">{error}</p>}
      <section className="flex flex-wrap items-end gap-3 rounded-xl border border-slate-800 p-4">
        <label className="text-sm">
          <span className="block text-xs uppercase tracking-wide text-slate-500">Hedge capital</span>
          <input
            type="number"
            min="1"
            value={capital}
            onChange={(event) => setCapital(event.target.value)}
            className="mt-1 w-40 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2"
          />
        </label>
        <button type="button" className="rounded-lg bg-sky-600 px-3 py-2 text-sm" onClick={saveCapital}>
          Save capital
        </button>
        <p className="text-xs text-slate-400">Risk per strategy stays at {config.risk_per_strategy_pct || 0.5}% of this amount.</p>
      </section>
      {notice && <p className="text-sm text-amber-200">{notice}</p>}
      {!active && proposal && !config.auto_enabled && (
        <section className="rounded-xl border border-sky-800 bg-sky-950/30 p-4 space-y-3">
          <div>
            <p className="text-xs uppercase tracking-widest text-sky-300">Strategy triggered · auto is off</p>
            <h3 className="text-lg font-semibold">{proposal.name}</h3>
          </div>
          <div className="flex flex-wrap items-end gap-3">
            <label className="text-sm">
              <span className="block text-xs uppercase tracking-wide text-slate-500">Lots</span>
              <input
                type="number"
                min="1"
                value={lots}
                onChange={(event) => {
                  const next = Math.max(1, Number(event.target.value) || 1)
                  setLots(next)
                  load(instrument, next)
                }}
                className="mt-1 w-24 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2"
              />
            </label>
            <button type="button" disabled={placing || proposal.can_place === false} className="rounded-lg bg-emerald-600 px-3 py-2 text-sm disabled:opacity-40" onClick={placeManual}>
              {placing ? 'Placing…' : 'Place order'}
            </button>
          </div>
          <div className="grid gap-3 md:grid-cols-4 text-sm">
            <Card label="Stop" value={money(proposal.stop_pnl)} />
            <Card label="Target" value={money(proposal.target_pnl)} />
            <Card label="Required amount" value={money(proposal.required_amount)} />
            <Card label="Capital now" value={money(proposal.capital)} />
            <Card label="Max profit" value={money(proposal.max_profit)} />
            <Card label="Capital for 0.5% risk" value={money(proposal.capital_for_risk_cap)} />
          </div>
          {proposal.can_place === false && (
            <p className="text-sm text-amber-200">Raise capital to at least {money(proposal.required_amount)} before this lot size can be placed.</p>
          )}
          <ul className="text-xs text-slate-300 space-y-1">
            {(proposal.legs || []).map((leg) => (
              <li key={`${leg.symbol}-${leg.side}`}>{leg.side} {leg.symbol} qty {leg.qty} @ {leg.ltp}</li>
            ))}
          </ul>
        </section>
      )}
      <section className="grid gap-3 md:grid-cols-4">
        <Card label="Regime" value={desk?.regime?.regime || '—'} />
        <Card label="Mode" value={desk?.mode || '—'} />
        <Card label="Spot" value={desk?.spot ? Number(desk.spot).toLocaleString('en-IN') : '—'} />
        <Card label="Today" value={money(desk?.daily_pnl)} />
      </section>
      <section className="flex flex-wrap gap-2">
        <button type="button" className="rounded-lg border border-slate-700 px-3 py-2 text-sm" onClick={() => save({ profile: config.profile === 'scalping' ? 'intraday' : 'scalping' })}>
          Profile: {config.profile || 'intraday'}
        </button>
        <button type="button" className="rounded-lg border border-slate-700 px-3 py-2 text-sm" onClick={() => save({ auto_enabled: !config.auto_enabled })}>
          Auto: {config.auto_enabled ? 'on' : 'off'}
        </button>
        {STRATEGIES.map(([code, label]) => (
          <button
            key={code}
            type="button"
            className={`rounded-lg px-3 py-2 text-xs ${config.enabled_strategies?.[code] ? 'bg-slate-800' : 'border border-slate-800 text-slate-500'}`}
            onClick={() => save({ enabled_strategies: { ...config.enabled_strategies, [code]: !config.enabled_strategies?.[code] } })}
          >
            {code} {label}
          </button>
        ))}
      </section>
      {active && (
        <section className="rounded-xl border border-slate-800 p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <h3 className="font-semibold">{active.name || active.strategy}</h3>
            <button
              type="button"
              disabled={exiting}
              className="rounded-lg bg-rose-600 px-3 py-2 text-sm disabled:opacity-40"
              onClick={emergencyExit}
            >
              {exiting ? 'Closing…' : 'Emergency exit'}
            </button>
          </div>
          <p className="text-xs text-slate-400">The bot closes this position when P&amp;L hits the stop or the target, including when auto trading is off.</p>
          <div className="grid gap-3 md:grid-cols-4 text-sm">
            <Card label="Combined P&L" value={money(active.combined_pnl)} />
            <Card label="Stop" value={money(active.stop_pnl)} />
            <Card label="Target" value={money(active.target_pnl)} />
            <Card label="Max profit" value={money(active.max_profit)} />
            <Card label="Max loss" value={money(active.max_loss)} />
            <Card label="Breakeven" value={(active.breakevens || []).join(' / ') || '—'} />
          </div>
          <ul className="text-xs text-slate-300 space-y-1">
            {(active.legs || []).map((leg) => (
              <li key={leg.leg_id}>
                {leg.side} {leg.symbol} qty {leg.qty} entry {leg.entry} mark {leg.ltp}
              </li>
            ))}
          </ul>
          <Payoff points={active.payoff_curve || []} />
        </section>
      )}
      <section className="rounded-xl border border-slate-800 p-4">
        <h3 className="text-sm font-semibold">Option chain</h3>
        <div className="mt-2 max-h-64 overflow-auto text-xs">
          <table className="w-full">
            <thead className="text-slate-500">
              <tr>
                <th className="text-left">Strike</th>
                <th>Type</th>
                <th>LTP</th>
                <th>Delta</th>
                <th>IV</th>
                <th>OI</th>
              </tr>
            </thead>
            <tbody>
              {(desk?.chain_rows || []).map((row) => (
                <tr key={`${row.symbol}-${row.option_type}`} className="border-t border-slate-900">
                  <td>{row.strike}</td>
                  <td className="text-center">{row.option_type}</td>
                  <td className="text-center">{row.ltp}</td>
                  <td className="text-center">{row.delta}</td>
                  <td className="text-center">{row.iv}</td>
                  <td className="text-center">{row.oi}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <HedgeBacktestPanel instrument={instrument} />
      <section className="text-sm text-slate-400">
        <p>Trades {desk?.history?.length || 0}. Reason: {desk?.regime?.reason || '—'}</p>
        {(desk?.blocked || []).length > 0 && <p className="text-amber-300">{desk.blocked.join(', ')}</p>}
      </section>
    </div>
  )
}

function Card({ label, value }) {
  return (
    <div className="rounded-lg border border-slate-800 px-3 py-2">
      <p className="text-[11px] uppercase tracking-wide text-slate-500">{label}</p>
      <p className="mt-1 font-semibold text-slate-100">{value}</p>
    </div>
  )
}

function Payoff({ points }) {
  if (!points.length) return null
  const values = points.map((point) => point.pnl)
  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = max - min || 1
  const coords = points.map((point, index) => {
    const x = (index / Math.max(points.length - 1, 1)) * 280 + 10
    const y = 90 - ((point.pnl - min) / span) * 70
    return `${x},${y}`
  }).join(' ')
  return (
    <svg viewBox="0 0 300 100" className="h-28 w-full rounded bg-slate-950">
      <polyline fill="none" stroke="#38bdf8" strokeWidth="2" points={coords} />
    </svg>
  )
}
