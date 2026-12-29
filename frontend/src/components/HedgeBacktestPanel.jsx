import { useState } from 'react'
import api from '../api'

const STRATEGIES = [
  ['', 'Regime selector'],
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

function isoDaysAgo(days) {
  const date = new Date()
  date.setDate(date.getDate() - days)
  return date.toISOString().slice(0, 10)
}

export default function HedgeBacktestPanel({ instrument = 'nifty50', onInstrument }) {
  const [fromDate, setFromDate] = useState(isoDaysAgo(5))
  const [toDate, setToDate] = useState(isoDaysAgo(0))
  const [interval, setInterval] = useState('5m')
  const [lots, setLots] = useState(1)
  const [capital, setCapital] = useState(500000)
  const [strategy, setStrategy] = useState('')
  const [running, setRunning] = useState(false)
  const [error, setError] = useState('')
  const [report, setReport] = useState(null)

  async function run() {
    setRunning(true)
    setError('')
    try {
      const res = await api.post(`/strategies/hedge/${instrument}/backtest`, {
        from_date: fromDate,
        to_date: toDate,
        interval,
        lots: Math.max(1, Number(lots) || 1),
        capital: Number(capital),
        strategy: strategy || null,
      }, { timeout: 180000 })
      setReport(res.data)
    } catch (err) {
      setReport(null)
      setError(err?.response?.data?.detail || 'Backtest failed')
    } finally {
      setRunning(false)
    }
  }

  const metrics = report?.metrics

  return (
    <section className="rounded-xl border border-slate-800 p-4 space-y-4">
      <div>
        <p className="text-xs uppercase tracking-widest text-sky-300">Options and futures hedge</p>
        <h3 className="text-lg font-semibold">Hedge backtest</h3>
        <p className="text-sm text-slate-400">
          Replays index candles through the same regime, strike, stop, and target rules. Option prices are Black-Scholes marks because historical chains are not stored. One position is sized at the lot count you enter and skipped when its max loss is above capital.
        </p>
      </div>
      <div className="flex flex-wrap items-end gap-3 text-sm">
        {onInstrument && (
          <label>
            <span className="block text-xs uppercase tracking-wide text-slate-500">Index</span>
            <select value={instrument} onChange={(event) => onInstrument(event.target.value)} className="mt-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2">
              <option value="nifty50">Nifty 50</option>
              <option value="banknifty">Bank Nifty</option>
            </select>
          </label>
        )}
        <label>
          <span className="block text-xs uppercase tracking-wide text-slate-500">From</span>
          <input type="date" value={fromDate} onChange={(event) => setFromDate(event.target.value)} className="mt-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2" />
        </label>
        <label>
          <span className="block text-xs uppercase tracking-wide text-slate-500">To</span>
          <input type="date" value={toDate} onChange={(event) => setToDate(event.target.value)} className="mt-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2" />
        </label>
        <label>
          <span className="block text-xs uppercase tracking-wide text-slate-500">Interval</span>
          <select value={interval} onChange={(event) => setInterval(event.target.value)} className="mt-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2">
            <option value="5m">5m</option>
            <option value="15m">15m</option>
            <option value="1m">1m</option>
          </select>
        </label>
        <label>
          <span className="block text-xs uppercase tracking-wide text-slate-500">Lots</span>
          <input type="number" min="1" value={lots} onChange={(event) => setLots(event.target.value)} className="mt-1 w-20 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2" />
        </label>
        <label>
          <span className="block text-xs uppercase tracking-wide text-slate-500">Capital</span>
          <input type="number" min="1" value={capital} onChange={(event) => setCapital(event.target.value)} className="mt-1 w-36 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2" />
        </label>
        <label>
          <span className="block text-xs uppercase tracking-wide text-slate-500">Strategy</span>
          <select value={strategy} onChange={(event) => setStrategy(event.target.value)} className="mt-1 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2">
            {STRATEGIES.map(([code, label]) => <option key={code || 'auto'} value={code}>{label}</option>)}
          </select>
        </label>
        <button type="button" disabled={running} onClick={run} className="rounded-lg bg-sky-600 px-3 py-2 disabled:opacity-40">
          {running ? 'Running…' : 'Run backtest'}
        </button>
      </div>
      {error && <p className="text-sm text-rose-300">{error}</p>}
      {metrics && (
        <div className="space-y-3">
          <p className="text-xs text-slate-400">
            {report.bars} bars · {report.data_source}
            {report.truncated ? ' · last 900 bars' : ''} · skipped {report.skipped}
            {report.regimes ? ` · regimes ${Object.entries(report.regimes).map(([name, count]) => `${name} ${count}`).join(', ')}` : ''}
          </p>
          {report.skip_reasons && Object.keys(report.skip_reasons).length > 0 && (
            <p className="text-xs text-amber-200">
              {Object.entries(report.skip_reasons).map(([reason, count]) => `${reason} (${count})`).join(' · ')}
            </p>
          )}
          <div className="grid gap-3 md:grid-cols-4 text-sm">
            <Stat label="Trades" value={metrics.trades} />
            <Stat label="Win rate" value={`${(metrics.win_rate * 100).toFixed(1)}%`} />
            <Stat label="Net P&L" value={money(metrics.total_pnl)} />
            <Stat label="Max drawdown" value={money(metrics.max_drawdown)} />
            <Stat label="Final capital" value={money(metrics.final_capital)} />
            <Stat label="Profit factor" value={metrics.profit_factor ?? '—'} />
          </div>
          <div className="max-h-64 overflow-auto text-xs">
            <table className="w-full">
              <thead className="text-slate-500">
                <tr>
                  <th className="text-left">Strategy</th>
                  <th>Exit</th>
                  <th>Lots</th>
                  <th className="text-right">P&L</th>
                </tr>
              </thead>
              <tbody>
                {(report.trades || []).slice(-30).map((row, index) => (
                  <tr key={`${row.opened_at}-${index}`} className="border-t border-slate-900">
                    <td>{row.name || row.strategy}</td>
                    <td className="text-center">{row.exit_reason || '—'}</td>
                    <td className="text-center">{row.lots ?? '—'}</td>
                    <td className="text-right">{money(row.pnl)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {(report.open || []).length > 0 && (
            <p className="text-xs text-amber-200">Still open at the end: {(report.open || []).map((row) => row.name).join(', ')}</p>
          )}
        </div>
      )}
    </section>
  )
}

function Stat({ label, value }) {
  return (
    <div className="rounded-lg border border-slate-800 px-3 py-2">
      <p className="text-[11px] uppercase tracking-wide text-slate-500">{label}</p>
      <p className="mt-1 font-semibold text-slate-100">{value}</p>
    </div>
  )
}
