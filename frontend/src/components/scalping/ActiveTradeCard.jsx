/** Active trade tracker — v3 quick exit monitoring. */
export default function ActiveTradeCard({ trade, onEmergencyClose, closing = false }) {
  if (!trade) return null
  const pnl = trade.unrealized_pnl ?? 0
  const aiExit = trade.ai_exit
  const barsLeft = Math.max(0, (trade.max_hold_bars || 10) - (trade.bars_held || 0))
  const premium = Number(trade.current_ltp || trade.entry || 0)
  const indexSpot = Number(trade.index_spot || trade.entry_spot || 0)

  return (
    <div className="rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-3 min-w-0 max-w-full overflow-hidden">
      <div className="flex flex-col gap-2 sm:flex-row sm:justify-between sm:items-start min-w-0">
        <div className="min-w-0 flex-1">
          <p className="font-semibold break-words">
            {trade.signal_type} · {trade.option_symbol}
          </p>
          <p className="text-xs text-slate-500 break-words">
            Entry ₹{Number(trade.entry || 0).toFixed(2)}
            {indexSpot > 0 && ` · Index ${indexSpot.toFixed(1)}`}
            {trade.target_pts != null && ` · T +${trade.target_pts} / SL −${trade.stop_pts}`}
          </p>
          {aiExit?.action === 'EXIT' && (
            <span className="text-xs bg-rose-500/20 text-rose-300 px-2 py-0.5 rounded mt-1 inline-block break-words">
              AI: {aiExit.mode || 'quick exit'} — {aiExit.reasoning}
            </span>
          )}
        </div>
        <div className="text-left sm:text-right font-mono text-sm shrink-0 flex sm:block gap-3 sm:gap-0">
          <p>LTP ₹{premium.toFixed(2)}</p>
          <p className={pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}>P&L ₹{Number(pnl).toFixed(2)}</p>
        </div>
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-slate-500 mt-2">
        <span>Premium T ₹{Number(trade.target).toFixed(2)}</span>
        <span>SL ₹{Number(trade.stoploss).toFixed(2)}</span>
        <span>
          {trade.bars_held ?? 0}/{trade.max_hold_bars ?? 10} bars
        </span>
        <span>{barsLeft} bars to time exit</span>
        {trade.mark_source && <span>Mark {trade.mark_source}</span>}
      </div>
      {trade.dynamic_sl != null && (
        <div className="mt-3 space-y-2">
          <div className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
            <span>Entry ₹{Number(trade.entry || 0).toFixed(2)}</span>
            <span>High ₹{Number(trade.highest_premium || trade.entry || 0).toFixed(2)}</span>
            <span>Initial SL ₹{Number(trade.dynamic_initial_sl || 0).toFixed(2)}</span>
            <span>Trail SL ₹{Number(trade.dynamic_sl || 0).toFixed(2)}</span>
            <span>Profit {Number(trade.profit_pct || 0).toFixed(1)}%</span>
            <span>Locked ₹{Number(trade.locked_profit || 0).toFixed(2)}</span>
            <span>{trade.trailing_active ? 'Trail active' : 'Initial SL'}</span>
            <span>{trade.trailing_method || 'percentage'} · {trade.momentum_status || 'unknown'}</span>
          </div>
          <TrailChart updates={trade.trail_updates || []} />
        </div>
      )}
      <div className="mt-3 flex justify-stretch sm:justify-end">
        <button
          type="button"
          onClick={() => onEmergencyClose?.(trade)}
          disabled={closing}
          className="w-full sm:w-auto rounded-md border border-rose-500/40 bg-rose-500/10 px-3 py-2 text-xs font-semibold text-rose-300 hover:bg-rose-500/20 disabled:cursor-not-allowed disabled:opacity-60 min-h-[44px]"
        >
          {closing ? 'Closing…' : 'Emergency Close'}
        </button>
      </div>
    </div>
  )
}

function TrailChart({ updates }) {
  if (!updates.length) return null
  const values = updates.map((point) => Number(point.sl))
  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = max - min || 1
  const coords = updates.map((point, index) => {
    const x = (index / Math.max(updates.length - 1, 1)) * 280 + 10
    const y = 70 - ((Number(point.sl) - min) / span) * 50
    return `${x},${y}`
  }).join(' ')
  return (
    <svg viewBox="0 0 300 80" className="h-16 w-full rounded bg-slate-950">
      <polyline fill="none" stroke="#fb7185" strokeWidth="2" points={coords} />
    </svg>
  )
}
