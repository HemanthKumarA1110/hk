import { useEffect, useState } from 'react'
import { fetchTradingMode, setTradingMode } from '../services/angelOneApi'

export default function TradingModeBar() {
  const [mode, setMode] = useState('live')
  const [pending, setPending] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let cancelled = false
    fetchTradingMode()
      .then((data) => {
        if (!cancelled) setMode(data?.mode === 'paper' ? 'paper' : 'live')
      })
      .catch(() => {
        if (!cancelled) setMode('live')
      })
    return () => {
      cancelled = true
    }
  }, [])

  async function apply(next, confirmLive = false) {
    setBusy(true)
    setError('')
    try {
      const data = await setTradingMode(next, confirmLive)
      setMode(data?.mode === 'paper' ? 'paper' : 'live')
      setPending('')
      window.dispatchEvent(new CustomEvent('trading-mode-changed', { detail: data?.mode }))
    } catch (err) {
      setError(err?.response?.data?.detail || 'Mode switch failed')
    } finally {
      setBusy(false)
    }
  }

  const paper = mode === 'paper'

  return (
    <>
      <div
        className={`mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border px-3 py-2 ${
          paper ? 'border-amber-500/70 bg-amber-500/10' : 'border-emerald-700/60 bg-emerald-950/40'
        }`}
      >
        <div>
          <p className={`text-xs font-semibold tracking-widest ${paper ? 'text-amber-300' : 'text-emerald-300'}`}>
            {paper ? 'PAPER TRADING' : 'LIVE TRADING'}
          </p>
          <p className="text-xs text-slate-400">
            {paper
              ? 'Orders are simulated. Angel One is not used for entries or exits.'
              : 'Orders are sent to Angel One.'}
          </p>
        </div>
        <div className="flex rounded-lg border border-slate-700 p-0.5">
          <button
            type="button"
            disabled={busy || !paper}
            onClick={() => setPending('live')}
            className={`rounded-md px-3 py-1.5 text-xs font-semibold ${
              !paper ? 'bg-emerald-600 text-white' : 'text-slate-300 hover:bg-slate-800'
            }`}
          >
            LIVE
          </button>
          <button
            type="button"
            disabled={busy || paper}
            onClick={() => setPending('paper')}
            className={`rounded-md px-3 py-1.5 text-xs font-semibold ${
              paper ? 'bg-amber-500 text-slate-950' : 'text-slate-300 hover:bg-slate-800'
            }`}
          >
            PAPER
          </button>
        </div>
      </div>
      {error && <p className="mb-3 text-sm text-rose-300">{error}</p>}
      {pending && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4">
          <div className="w-full max-w-md rounded-xl border border-slate-700 bg-slate-900 p-5">
            <h3 className="text-lg font-semibold">
              {pending === 'live' ? 'Switch to live trading?' : 'Switch to paper trading?'}
            </h3>
            <p className="mt-2 text-sm text-slate-300">
              {pending === 'live'
                ? 'New Nifty and Bank Nifty signals will place real Angel One orders. Open paper positions stay in the paper book and are not moved.'
                : 'New Nifty and Bank Nifty signals will be simulated. Swing and intraday will not send live orders. Open live positions stay live and are not moved.'}
            </p>
            <div className="mt-4 flex justify-end gap-2">
              <button
                type="button"
                className="rounded-lg border border-slate-600 px-3 py-2 text-sm"
                onClick={() => setPending('')}
                disabled={busy}
              >
                Cancel
              </button>
              <button
                type="button"
                className={`rounded-lg px-3 py-2 text-sm font-semibold ${
                  pending === 'live' ? 'bg-emerald-600' : 'bg-amber-500 text-slate-950'
                }`}
                disabled={busy}
                onClick={() => apply(pending, pending === 'live')}
              >
                {busy ? 'Switching…' : 'Confirm'}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  )
}
