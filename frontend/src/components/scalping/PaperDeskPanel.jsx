import { useEffect, useState } from 'react'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { fetchPaperSummary } from '../../services/angelOneApi'

function money(value) {
  const num = Number(value || 0)
  return `${num < 0 ? '-' : ''}₹${Math.abs(num).toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
}

export default function PaperDeskPanel({ instrument }) {
  const [summary, setSummary] = useState(null)

  useEffect(() => {
    let cancelled = false
    const load = () => {
      fetchPaperSummary()
        .then((data) => {
          if (!cancelled) setSummary(data)
        })
        .catch(() => {
          if (!cancelled) setSummary(null)
        })
    }
    load()
    const timer = window.setInterval(load, 12000)
    const onMode = () => load()
    window.addEventListener('trading-mode-changed', onMode)
    return () => {
      cancelled = true
      window.clearInterval(timer)
      window.removeEventListener('trading-mode-changed', onMode)
    }
  }, [])

  if (!summary || summary.mode !== 'paper') return null

  const book = summary.books?.[instrument] || {}
  const positions = (summary.positions || []).filter((row) => row.instrument === instrument)
  const history = (summary.history || []).filter((row) => row.instrument === instrument)
  const stats = summary.performance || {}

  return (
    <section className="rounded-xl border border-amber-500/40 bg-slate-900/80 p-4 space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-xs uppercase tracking-widest text-amber-300">Paper book</p>
          <p className="text-sm text-slate-400">Virtual capital {money(summary.capital)} of {money(summary.starting_capital)}</p>
        </div>
        <p className="text-sm text-slate-300">Realized {money(summary.realized_pnl)} · Today {money(book.daily_pnl)}</p>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-sm">
        <Stat label="Trades" value={stats.total_trades ?? 0} />
        <Stat label="Win rate" value={`${stats.win_rate ?? 0}%`} />
        <Stat label="Profit factor" value={stats.profit_factor ?? 0} />
        <Stat label="Max drawdown" value={money(stats.max_drawdown)} />
      </div>
      {summary.equity_curve?.length > 0 && (
        <div className="h-40">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={summary.equity_curve}>
              <CartesianGrid stroke="#1e293b" />
              <XAxis dataKey="label" hide />
              <YAxis stroke="#94a3b8" width={64} />
              <Tooltip />
              <Line type="monotone" dataKey="equity" stroke="#f59e0b" dot={false} strokeWidth={2} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
      <div>
        <h3 className="text-sm font-semibold text-slate-200">Open paper positions</h3>
        {positions.length === 0 ? (
          <p className="mt-1 text-xs text-slate-500">No open paper position on this desk.</p>
        ) : (
          <ul className="mt-2 space-y-1 text-xs text-slate-300">
            {positions.map((row) => (
              <li key={row.order_id || row.option_symbol}>
                {row.option_symbol} · qty {Number(row.lots || 0) * Number(row.lot_size || 0)} · entry {row.entry}
              </li>
            ))}
          </ul>
        )}
      </div>
      <div>
        <h3 className="text-sm font-semibold text-slate-200">Paper order history</h3>
        {history.length === 0 ? (
          <p className="mt-1 text-xs text-slate-500">No closed paper trades yet.</p>
        ) : (
          <ul className="mt-2 max-h-40 space-y-1 overflow-auto text-xs text-slate-300">
            {history.slice().reverse().map((row, index) => (
              <li key={`${row.order_id || row.option_symbol}-${index}`}>
                {row.option_symbol} · {row.exit_reason || 'closed'} · {money(row.pnl ?? row.net_pnl)}
              </li>
            ))}
          </ul>
        )}
      </div>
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
