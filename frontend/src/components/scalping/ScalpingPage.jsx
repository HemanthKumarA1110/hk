import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useAngelOneWebSocket } from '../../hooks/useAngelOneWebSocket'
import { useScalpingStrategy } from '../../hooks/useScalpingStrategy'
import { useAIDecision } from '../../hooks/useAIDecision'
import { useBacktest } from '../../hooks/useBacktest'
import { saveScalpingDeskConfig, toggleScalpingAutoTrading, runWeeklyParameterTune, refreshScalpingSession } from '../../services/angelOneApi'
import { closeActiveScalpingTrade, startMarketStream } from '../../api'
import { INSTRUMENT_META } from '../../types/scalping.types'
import LiveChart from './LiveChart'
import DynamicTrailingPanel from './DynamicTrailingPanel'
import TradeConfigPanel from './TradeConfigPanel'
import AIAutoToggle from './AIAutoToggle'
import SignalCard from './SignalCard'
import ActiveTradeCard from './ActiveTradeCard'
import DailyPnLBar from './DailyPnLBar'
import SMCDashboardBar from './SMCDashboardBar'
import BacktestModule from './BacktestModule'
import AIOptimizationPanel from './AIOptimizationPanel'
import StrategySelectorPanel from './StrategySelectorPanel'
import StreamStatusPanel from './StreamStatusPanel'
import PaperDeskPanel from './PaperDeskPanel'
import { filterStrategiesForDesk } from '../../utils/strategyFilters'

/**
 * Shared scalping desk page for NIFTY / BANKNIFTY.
 * @param {{ instrument: 'nifty50' | 'banknifty' }} props
 */
export default function ScalpingDeskPage({ instrument }) {
  const meta = INSTRUMENT_META[instrument]
  const { desk, loading, error, refresh, evaluate } = useScalpingStrategy(instrument, 12000)
  const lastWsRefresh = useRef(0)
  const debouncedRefresh = useCallback(() => {
    const now = Date.now()
    if (now - lastWsRefresh.current < 15000) return
    lastWsRefresh.current = now
    refresh()
  }, [refresh])
  useAngelOneWebSocket(debouncedRefresh)
  const ai = useAIDecision(desk)
  const backtest = useBacktest(instrument)

  const [config, setConfig] = useState(null)
  const [toast, setToast] = useState('')
  const [optimization, setOptimization] = useState(null)
  const [closingOrderId, setClosingOrderId] = useState('')
  const [refreshingSession, setRefreshingSession] = useState(false)

  useEffect(() => {
    const onBrokerChanged = () => {
      lastWsRefresh.current = 0
      refresh()
    }
    window.addEventListener('broker-changed', onBrokerChanged)
    return () => window.removeEventListener('broker-changed', onBrokerChanged)
  }, [refresh])

  useEffect(() => {
    if (desk?.config) setConfig(desk.config)
  }, [desk?.config])

  const scalpingStrategies = useMemo(
    () => filterStrategiesForDesk('scalping', desk?.available_strategies || []),
    [desk?.available_strategies]
  )

  const showToast = useCallback((msg) => {
    setToast(msg)
    setTimeout(() => setToast(''), 4000)
  }, [])

  useEffect(() => {
    if (desk?.signal?.status === 'approved') showToast(`Signal: ${desk.signal.signal_type} · AI ${desk.signal.ai?.confidence}%`)
  }, [desk?.signal?.timestamp, showToast])

  const persistConfig = useCallback(
    async (next) => {
      setConfig(next)
      try {
        const saved = await saveScalpingDeskConfig(instrument, next)
        // Config save refreshes session capital from broker when auto-sync is on.
        if (saved && typeof saved === 'object') {
          setConfig(saved)
        }
        showToast('Configuration saved')
        refresh()
      } catch {
        showToast('Failed to save config')
      }
    },
    [instrument, refresh, showToast]
  )

  const handleAutoToggle = async (enabled) => {
    try {
      if (enabled) {
        await startMarketStream().catch(() => null)
      }
      await toggleScalpingAutoTrading(instrument, enabled)
      showToast(
        enabled
          ? 'AI Auto Trading enabled — Live Market Engine turned ON for ticks'
          : 'AI Auto Trading disabled'
      )
      refresh()
    } catch {
      showToast('Failed to toggle auto trading')
    }
  }

  const handleBacktest = async (form) => {
    const data = await backtest.run({
      ...form,
      capital: cfg.capital,
      max_loss_per_day: cfg.max_loss_per_day,
      capital_utilization_pct: cfg.capital_utilization_pct ?? 1,
    })
    if (data?.total_trades != null) {
      showToast(`Backtest complete: ${data.total_trades} trades`)
      backtest.optimize(data).then((opt) => {
        if (opt) setOptimization(opt)
      })
    }
  }

  const handleWeeklyTune = async (apply = false) => {
    try {
      const tuning = await runWeeklyParameterTune(instrument, { apply, days: 5 })
      showToast(
        apply
          ? `Weekly tune applied (${tuning.mode}) — vol ${tuning.vol_ratio}`
          : `Weekly tune: ${tuning.mode} · ${tuning.confidence} confidence`
      )
      refresh()
    } catch {
      showToast('Weekly parameter tune failed')
    }
  }

  const handleRefreshSession = async () => {
    const confirmed = window.confirm(
      'Start a fresh auto-trade session?\n\n' +
        'Trade count, daily P&L, win/loss streaks and capital guards restart from zero. ' +
        'Closed history is archived and will no longer count.\n\n' +
        'Market hours, stream and expiry safety checks still apply.'
    )
    if (!confirmed) return
    setRefreshingSession(true)
    try {
      const result = await refreshScalpingSession(instrument)
      showToast(
        `Fresh session #${result.session_epoch} started — guards reset` +
          (result.archived_trades ? ` · ${result.archived_trades} trade(s) archived` : '')
      )
      refresh()
    } catch (err) {
      showToast(err?.response?.data?.detail || 'Fresh session failed')
    } finally {
      setRefreshingSession(false)
    }
  }

  const handleEmergencyClose = async (trade) => {
    const label = trade?.option_symbol || `${trade?.signal_type || 'Active'} trade`
    const confirmed = window.confirm(`Close ${label} immediately at market?`)
    if (!confirmed) return
    const closeKey = trade?.order_id || trade?.option_symbol || 'active'
    setClosingOrderId(closeKey)
    try {
      const result = await closeActiveScalpingTrade(instrument)
      showToast(result?.message || 'Active trade closed')
      refresh()
    } catch (err) {
      showToast(err?.response?.data?.detail || 'Emergency close failed')
    } finally {
      setClosingOrderId('')
    }
  }

  const strikes = desk?.strikes || {}
  const atmCe = strikes.atm_ce
  const atmPe = strikes.atm_pe
  const cfg = config || desk?.config || {}
  const optionLtp = atmCe?.ltp || atmPe?.ltp || 0

  return (
    <div className="space-y-6 min-w-0 max-w-full overflow-x-hidden">
      {toast && (
        <div className="fixed top-16 right-4 left-4 z-50 rounded-lg bg-slate-800 border border-slate-600 px-4 py-2 text-sm shadow-lg md:left-auto md:top-4 md:max-w-sm">
          {toast}
        </div>
      )}

      <PaperDeskPanel instrument={instrument} />

      <header className="flex flex-wrap items-start justify-between gap-4 min-w-0">
        <div className="min-w-0 flex-1">
          <p className="text-amber-400 text-xs uppercase tracking-widest">Scalping Desk</p>
          <h2 className="text-2xl sm:text-3xl font-bold mt-1 break-words">{meta.label}</h2>
          <p className="text-slate-400 mt-1 text-sm sm:text-base break-words">
            3 Nifty / 5 Bank Nifty strategies · buy CE/PE only · {desk?.trading_mode === 'paper' ? 'paper simulation' : 'live broker auto-trading'}
          </p>
          <p className="text-xs mt-2 text-slate-500 break-words">
            Desk orders are live MARKET/MIS via broker · turn on AI Auto Trading for entries
          </p>
          <p className="text-xs text-slate-500 mt-2 break-words">
            Spot ₹{Number(desk?.spot || 0).toLocaleString('en-IN')} ({desk?.spot_change_pct ?? 0}%)
            · {desk?.strategy_label || 'AI Adaptive Scalp'} v{desk?.strategy_version || 4}
            {desk?.strategy_selection?.regime && ` · ${desk.strategy_selection.regime}`}
            {desk?.session_epoch ? ` · Fresh session #${desk.session_epoch}` : ''}
          </p>
        </div>
        <div className="flex flex-col sm:flex-row gap-2 w-full sm:w-auto shrink-0">
          <button
            type="button"
            onClick={handleRefreshSession}
            disabled={refreshingSession || (desk?.active_trades || []).length > 0}
            title={
              (desk?.active_trades || []).length > 0
                ? 'Close the active trade before starting a fresh session'
                : 'Fresh auto-trade session — ignore prior trade count and PnL for guards'
            }
            className="w-full sm:w-auto shrink-0 rounded-lg bg-slate-800 hover:bg-slate-700 border border-slate-600 text-slate-100 font-semibold px-5 py-2.5 min-h-[44px] disabled:opacity-50"
          >
            {refreshingSession ? 'Refreshing…' : '↻ Refresh Session'}
          </button>
          <button
            type="button"
            onClick={evaluate}
            disabled={loading}
            className="w-full sm:w-auto shrink-0 rounded-lg bg-amber-500 hover:bg-amber-400 text-slate-950 font-semibold px-5 py-2.5 min-h-[44px] disabled:opacity-50"
          >
            {loading ? 'Evaluating…' : 'Run Strategy'}
          </button>
        </div>
      </header>

      {error && <p className="text-rose-400 text-sm">{error}</p>}

      <AIAutoToggle
        enabled={Boolean(cfg.auto_trading_enabled)}
        onToggle={handleAutoToggle}
      />

      <StreamStatusPanel deskStatus={desk?.stream_status} onStreamStarted={refresh} />

      <DailyPnLBar summary={desk?.daily_summary} guards={desk?.guards} dailyStop={desk?.daily_stop} />
      <SMCDashboardBar stats={desk?.smc_dashboard} />

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_320px] min-w-0">
        <div className="space-y-6 min-w-0 max-w-full">
          <LiveChart candles={desk?.candles || []} timeframe={cfg.timeframe || '1m'} />

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 sm:p-4 min-w-0 max-w-full overflow-hidden">
            <h3 className="font-semibold mb-3 break-words">
              Option Strikes · Spot {Number(desk?.spot || 0).toFixed(0)}
            </h3>
            <div className="grid grid-cols-2 md:grid-cols-3 gap-2 sm:gap-3 text-sm min-w-0">
              <StrikeBox title="ATM CE" data={atmCe} />
              <StrikeBox title="ATM PE" data={atmPe} />
              <StrikeBox title="ITM CE" data={strikes.itm_ce} />
              <StrikeBox title="OTM CE" data={strikes.otm_ce} />
              <StrikeBox title="ITM PE" data={strikes.itm_pe} />
              <StrikeBox title="OTM PE" data={strikes.otm_pe} />
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 sm:p-4 min-w-0 max-w-full overflow-hidden">
            <h3 className="font-semibold mb-3">Live Signals</h3>
            <div className="space-y-2 max-h-80 overflow-y-auto overflow-x-hidden min-w-0">
              {(desk?.signals || []).length === 0 && !ai.latest && (
                <p className="text-sm text-slate-500">No signals — waiting for setup confirmation…</p>
              )}
              {ai.latest && <SignalCard signal={ai.latest} />}
              {(desk?.signals || []).slice(1).map((s, i) => (
                <SignalCard key={`${s.timestamp}-${i}`} signal={s} />
              ))}
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 sm:p-4 min-w-0 max-w-full overflow-hidden">
            <h3 className="font-semibold mb-3">Active Trades</h3>
            <div className="space-y-2 min-w-0">
              {(desk?.active_trades || []).length === 0 && (
                <p className="text-sm text-slate-500">No open positions</p>
              )}
              {(desk?.active_trades || []).map((t, i) => (
                <ActiveTradeCard
                  key={t.order_id || i}
                  trade={t}
                  onEmergencyClose={handleEmergencyClose}
                  closing={closingOrderId === (t.order_id || t.option_symbol || 'active')}
                />
              ))}
            </div>
          </section>

          <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 sm:p-4 min-w-0 max-w-full">
            <h3 className="font-semibold mb-3">Today&apos;s History</h3>
            <div className="overflow-x-auto -mx-1 px-1 overscroll-x-contain">
              <table className="w-full text-sm min-w-[360px]">
                <thead>
                  <tr className="text-slate-500 border-b border-slate-800">
                    <th className="py-2 text-left pr-2">Type</th>
                    <th className="py-2 px-1">Entry</th>
                    <th className="py-2 px-1">Exit</th>
                    <th className="py-2 px-1">P&L</th>
                    <th className="py-2 pl-1">AI</th>
                  </tr>
                </thead>
                <tbody>
                  {(desk?.trade_history || []).map((t, i) => (
                    <tr key={i} className="border-b border-slate-800/60">
                      <td className="py-2 pr-2 whitespace-nowrap">{t.signal_type}</td>
                      <td className="py-2 px-1 text-center font-mono whitespace-nowrap">₹{t.entry}</td>
                      <td className="py-2 px-1 text-center font-mono whitespace-nowrap">₹{t.exit ?? '—'}</td>
                      <td className={`py-2 px-1 text-center font-mono whitespace-nowrap ${(t.pnl || 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                        ₹{t.pnl ?? '—'}
                      </td>
                      <td className="py-2 pl-1 text-center whitespace-nowrap">{t.ai?.confidence ?? '—'}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>

        <div className="space-y-4 min-w-0 max-w-full">
          <StrategySelectorPanel
            selection={desk?.strategy_selection}
            availableStrategies={scalpingStrategies}
            strategyFamilies={desk?.strategy_families}
            marketRegime={desk?.market_regime}
            mtfContext={desk?.mtf_context}
            orbConfirmation={desk?.orb_confirmation}
            expiryHandler={desk?.expiry_handler}
            eodReview={desk?.eod_review}
            weeklyTuning={desk?.weekly_tuning}
            onWeeklyTune={handleWeeklyTune}
            lastPattern={desk?.last_pattern}
            lastLossAutopsy={desk?.last_loss_autopsy}
            lastWinReinforcement={desk?.last_win_reinforcement}
            config={cfg}
            onChange={persistConfig}
          />
          <DynamicTrailingPanel config={cfg} onChange={persistConfig} />
          <TradeConfigPanel
            instrument={instrument}
            config={cfg}
            onChange={persistConfig}
            optionLtp={optionLtp}
            computedLots={desk?.computed_lots}
            capitalInfo={desk?.capital_info}
            positionSizing={desk?.position_sizing}
          />
        </div>
      </div>

      <BacktestModule
        instrument={instrument}
        backtest={backtest}
        onRun={handleBacktest}
        strategies={scalpingStrategies}
        deskCapital={cfg.capital}
        capitalUtilizationPct={cfg.capital_utilization_pct ?? 1}
      />
      <AIOptimizationPanel
        optimization={optimization || backtest.optimization}
        strategyVersion={desk?.strategy_version || 1}
        onApply={() => {
          showToast('Strategy parameters updated from AI suggestions')
          refresh()
        }}
      />    </div>
  )
}

function StrikeBox({ title, data }) {
  if (!data) {
    return (
      <div className="rounded-lg border border-slate-800 p-2.5 sm:p-3 text-slate-500 min-w-0 overflow-hidden">
        {title}: —
      </div>
    )
  }
  const ltp = Number(data.ltp || 0)
  return (
    <div className="rounded-lg border border-slate-800 p-2.5 sm:p-3 min-w-0 overflow-hidden">
      <p className="text-xs text-slate-500 truncate">
        {title} · {data.strike}
      </p>
      <p className="font-mono font-semibold">
        {ltp > 0 ? `₹${ltp.toFixed(2)}` : '…'}
      </p>
      <p
        className={`text-[11px] sm:text-xs leading-snug break-words ${
          (data.change_pct || 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'
        }`}
      >
        {ltp > 0
          ? `${data.change_pct}% · Vol ${data.volume ?? 0} · OI ${data.oi ?? 0}`
          : 'waiting for FO quote'}
      </p>
    </div>
  )
}
