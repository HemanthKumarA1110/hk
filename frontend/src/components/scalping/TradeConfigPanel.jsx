import { INSTRUMENT_META } from '../../types/scalping.types'
import { brokerLabel } from '../../utils/brokerLabels'

/** Trade configuration — long CE/PE buys sized from deployable capital. */
export default function TradeConfigPanel({
  instrument,
  config,
  onChange,
  optionLtp = 0,
  computedLots = 0,
  capitalInfo = null,
  positionSizing = null,
}) {
  const meta = INSTRUMENT_META[instrument]
  const lotSize = meta?.lotSize || config?.lot_size || 65
  const isIndexDesk = instrument === 'nifty50' || instrument === 'banknifty'
  const autoBroker = Boolean(config?.auto_capital_from_broker ?? true)
  const liveSession = Number(capitalInfo?.session_start_capital)
  const liveBrokerRaw = capitalInfo?.broker_available_cash
  const liveBroker = liveBrokerRaw != null && liveBrokerRaw !== '' ? Number(liveBrokerRaw) : NaN
  const capitalBrokerName = brokerLabel(
    capitalInfo?.session_capital_broker || capitalInfo?.active_broker
  )
  const usingBroker =
    autoBroker &&
    (capitalInfo?.session_capital_source === 'broker' ||
      (Number.isFinite(liveBroker) && liveBroker > 0))
  const displayCapital =
    usingBroker && Number.isFinite(liveSession) && liveSession > 0
      ? liveSession
      : Number(config?.capital ?? 100000)
  const deployable = Number(
    capitalInfo?.deployable_capital ?? (usingBroker && Number.isFinite(liveSession) ? liveSession : config?.capital ?? 0)
  )
  const premium = Number(optionLtp || positionSizing?.option_premium || 0)
  const utilizationLots =
    premium > 0 ? Math.floor(deployable / (premium * lotSize)) : Number(computedLots || positionSizing?.lots || 0)
  const displayLots = Math.max(utilizationLots, 0)

  const update = (key, value) => onChange({ ...config, [key]: value })

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 sm:p-4 space-y-4 min-w-0 max-w-full overflow-hidden">
      <div className="min-w-0">
        <p className="text-amber-400 text-xs uppercase tracking-widest">Configuration</p>
        <h3 className="font-semibold text-lg">Trade Settings</h3>
        <p className="text-xs text-slate-500 mt-1 break-words">
          {config?.strategy_label || 'AI Adaptive Scalp'} v{config?.strategy_version || 4}
        </p>
      </div>

      {isIndexDesk && (
        <div className="rounded-lg border border-amber-500/20 bg-amber-500/5 p-3 text-xs text-slate-300 space-y-2 min-w-0">
          <p className="text-amber-300 font-medium">Option buy only · CE on CALL · PE on PUT</p>
          <p className="break-words leading-relaxed">
            Entries are always long options (BUY CE or BUY PE). Exits square off the same contract — no
            option writing. Each entry uses up to {(Number(config?.capital_utilization_pct ?? 1) * 100).toFixed(0)}% of
            deployable capital. Intraday profits credit T+1 — sizing keeps session-start capital minus
            today&apos;s losses.
          </p>
          {capitalInfo?.session_start_capital != null && (
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 pt-1">
              <div className="min-w-0">
                <p className="text-slate-500">Session capital</p>
                <p className="font-mono text-slate-200 break-all">
                  ₹{Number(capitalInfo.session_start_capital).toLocaleString('en-IN')}
                </p>
                <p className="text-[10px] text-slate-500 capitalize break-words">
                  {capitalInfo.session_capital_source === 'broker'
                    ? `${capitalBrokerName} margin`
                    : autoBroker
                      ? 'fallback — broker cash not received yet'
                      : 'manual'}
                </p>
              </div>
              <div className="min-w-0">
                <p className="text-slate-500">Deployable now</p>
                <p className="font-mono text-emerald-300 break-all">
                  ₹{Number(capitalInfo.deployable_capital ?? 0).toLocaleString('en-IN')}
                </p>
                {capitalInfo.daily_pnl !== 0 && (
                  <p className="text-[10px] text-slate-500 break-words">
                    Today P&L ₹{Number(capitalInfo.daily_pnl).toLocaleString('en-IN')}
                  </p>
                )}
              </div>
            </div>
          )}
        </div>
      )}

      <div className="rounded-lg border border-cyan-500/20 bg-cyan-500/5 p-3 text-xs text-slate-300 space-y-1 min-w-0">
        <p className="text-cyan-400 font-medium">v4 adaptive — AI picks strategy per bar</p>
        <p className="break-words">4 strategies: Momentum · VWAP Bounce · Trend Follow · Volume Breakout</p>
        <p className="break-words">
          {Boolean(config?.battle_session_enabled ?? true)
            ? 'Battle session ON: 09:20–10:30 · 13:30–14:45 IST (Mon–Fri)'
            : 'Battle session OFF: entries 09:20–15:00 IST (Mon–Fri)'}
        </p>
        <p className="text-slate-500">Targets win rate over raw trade count</p>
      </div>

      {isIndexDesk && (
        <label className="flex items-start gap-2 text-sm cursor-pointer min-w-0">
          <input
            type="checkbox"
            checked={autoBroker}
            onChange={(e) => update('auto_capital_from_broker', e.target.checked)}
            className="mt-0.5 rounded border-slate-600 shrink-0"
          />
          <span className="text-slate-300 break-words">Auto-sync session capital from broker margin</span>
        </label>
      )}

      {isIndexDesk && (
        <div className="rounded-lg border border-cyan-500/25 bg-cyan-500/5 p-3 space-y-2 min-w-0">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="text-sm text-slate-200">Battle session windows</p>
              <p className="text-xs text-slate-500 mt-0.5 break-words">
                {Boolean(config?.battle_session_enabled ?? true)
                  ? 'ON — only 09:20–10:30 and 13:30–14:45 IST'
                  : 'OFF — trading allowed 09:20–3:00 PM IST'}
              </p>
            </div>
            <button
              type="button"
              onClick={() => update('battle_session_enabled', !(config?.battle_session_enabled ?? true))}
              className={`shrink-0 min-h-[44px] rounded-xl px-4 py-2 text-sm font-semibold ${
                Boolean(config?.battle_session_enabled ?? true)
                  ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                  : 'bg-slate-800 text-slate-300 border border-slate-600'
              }`}
            >
              {Boolean(config?.battle_session_enabled ?? true) ? 'Enabled' : 'Disabled'}
            </button>
          </div>
        </div>
      )}

      {isIndexDesk && (
        <label className="flex items-start gap-2 text-sm cursor-pointer rounded-lg border border-slate-800 bg-slate-950/40 p-3 min-w-0">
          <input
            type="checkbox"
            checked={Boolean(config?.expiry_restrictions_enabled ?? true)}
            onChange={(e) => update('expiry_restrictions_enabled', e.target.checked)}
            className="mt-0.5 rounded border-slate-600 shrink-0"
          />
          <span className="min-w-0">
            <span className="text-slate-200">Expiry-day restrictions</span>
            <span className="block text-xs text-slate-500 mt-0.5 break-words">
              When on, Nifty Thursday / Bank Nifty Wednesday expiry uses a tighter window (11:00–13:00)
              and fewer trades. Turn off to trade expiry like a normal session.
            </span>
          </span>
        </label>
      )}

      <label className="block text-sm min-w-0">
        <span className="text-slate-400 break-words">
          {autoBroker && isIndexDesk
            ? usingBroker
              ? `Session capital (INR) · ${capitalBrokerName}`
              : 'Fallback capital (INR)'
            : 'Capital Amount (INR)'}
        </span>
        <input
          type="number"
          value={displayCapital}
          readOnly={autoBroker && isIndexDesk && usingBroker}
          onChange={(e) => update('capital', Number(e.target.value))}
          className={`mt-1 w-full min-w-0 rounded-lg bg-slate-950 border border-slate-700 px-3 py-2.5 ${
            autoBroker && isIndexDesk && usingBroker ? 'text-emerald-300 cursor-default' : ''
          }`}
        />
        {autoBroker && isIndexDesk && (
          <span className="text-xs text-slate-500 mt-1 block break-words">
            {usingBroker && Number.isFinite(liveSession)
              ? `Synced from ${capitalBrokerName} available cash (₹${liveSession.toLocaleString('en-IN')}). Updates while flat; freezes during an open trade. Switching brokers reloads capital from the new broker.`
              : displayCapital === 0
                ? `Waiting for ${capitalBrokerName} margin… Connect the broker if needed, then this field updates automatically.`
                : 'Used only if broker cash cannot be fetched. Toggle auto-sync or save this panel to retry a live sync.'}
          </span>
        )}
      </label>

      <div className="rounded-lg border border-emerald-500/20 bg-emerald-500/5 p-3 text-xs text-slate-300 min-w-0">
        <p className="text-emerald-400 font-medium">AI sets profit target per trade</p>
        <p className="mt-1 break-words">
          Based on momentum, ATR, and your daily risk budget (capital · max loss · trades left).
        </p>
      </div>

      <label className="block text-sm min-w-0">
        <span className="text-slate-400">Max Loss Per Day (INR)</span>
        <input
          type="number"
          value={config?.max_loss_per_day ?? 5000}
          onChange={(e) => update('max_loss_per_day', Number(e.target.value))}
          className="mt-1 w-full min-w-0 rounded-lg bg-slate-950 border border-slate-700 px-3 py-2.5"
        />
      </label>

      <label className="block text-sm min-w-0">
        <span className="text-slate-400 break-words">Max Trades Per Day (0 = unlimited)</span>
        <input
          type="number"
          value={config?.max_trades_per_day ?? 3}
          onChange={(e) => update('max_trades_per_day', Number(e.target.value))}
          className="mt-1 w-full min-w-0 rounded-lg bg-slate-950 border border-slate-700 px-3 py-2.5"
        />
        <span className="text-xs text-slate-500 mt-1 block">
          Hard limit only. Set to 0 for no daily count cap.
        </span>
      </label>

      <label className="flex items-start gap-2 text-sm cursor-pointer rounded-lg border border-slate-800 bg-slate-950/40 p-3 min-w-0">
        <input
          type="checkbox"
          checked={Boolean(config?.ai_daily_stop_enabled ?? true)}
          onChange={(e) => update('ai_daily_stop_enabled', e.target.checked)}
          className="mt-0.5 rounded border-slate-600 shrink-0"
        />
        <span className="min-w-0">
          <span className="text-slate-200 break-words">AI daily stop (2 consecutive wins)</span>
          <span className="block text-xs text-slate-500 mt-0.5 break-words">
            When on, AI may lock the day after ~2 consecutive wins. Turn off for more trades — max loss and
            max trades still apply.
          </span>
        </span>
      </label>

      <div className="rounded-lg border border-slate-800 p-3 text-sm min-w-0">
        <p className="text-slate-500 text-xs uppercase">Lot Quantity (auto · full capital)</p>
        <p className="text-2xl font-semibold mt-1">{displayLots} lots</p>
        <p className="text-xs text-slate-500 mt-1 break-words">
          Lot size {lotSize} · Option LTP ₹{premium.toFixed(2)}
          {displayLots > 0 && premium > 0 && (
            <> · Deploy ₹{(displayLots * premium * lotSize).toLocaleString('en-IN')}</>
          )}
        </p>
        {positionSizing?.reason && (
          <p className="text-xs text-slate-500 mt-2 break-words">{positionSizing.reason}</p>
        )}
        {premium <= 0 && (
          <p className="text-xs text-amber-400/80 mt-2">Connect broker stream for live option premium.</p>
        )}
      </div>

      <div className="min-w-0">
        <p className="text-slate-400 text-sm mb-2">Timeframe</p>
        <div className="flex gap-2">
          {['1m', '3m'].map((tf) => (
            <button
              key={tf}
              type="button"
              onClick={() => update('timeframe', tf)}
              className={`flex-1 min-h-[44px] rounded-lg py-2.5 text-sm font-medium ${
                config?.timeframe === tf
                  ? 'bg-amber-500 text-slate-950'
                  : 'border border-slate-700 text-slate-400'
              }`}
            >
              {tf}
            </button>
          ))}
        </div>
      </div>
    </section>
  )
}
