import { useCallback, useEffect, useMemo, useState } from 'react'
import { fetchBrokerReports } from '../api'

const TABS = [
  { id: 'statement_ledger', label: 'Statement (Ledger)' },
  { id: 'trades_and_charges', label: 'Trades & Charges' },
  { id: 'order_history', label: 'Order History' },
  { id: 'profit_and_loss', label: 'Profit & Loss' },
  { id: 'trading_insights', label: 'Trading Insights' },
  { id: 'fund_transactions', label: 'Fund Transactions' },
  { id: 'download_reports', label: 'Download Reports' },
]

function formatMoney(value) {
  if (value === null || value === undefined || value === '') return '—'
  const num = Number(value)
  if (Number.isNaN(num)) return String(value)
  return `₹${num.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
}

function formatTime(value) {
  if (!value) return '—'
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('en-IN')
}

function catalogEntry(catalog, id) {
  return (catalog || []).find((item) => item.id === id) || null
}

function csvEscape(value) {
  const text = value === null || value === undefined ? '' : String(value)
  if (/[",\n]/.test(text)) return `"${text.replace(/"/g, '""')}"`
  return text
}

function downloadCsv(filename, headers, rows) {
  const lines = [headers.map(csvEscape).join(',')]
  for (const row of rows) {
    lines.push(headers.map((h) => csvEscape(row[h])).join(','))
  }
  const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(url)
}

function UnavailablePanel({ title, reason, angelAppUrl }) {
  return (
    <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-4 py-5 text-sm space-y-2">
      <p className="font-medium text-amber-200">{title} — not available via broker API</p>
      <p className="text-slate-400">{reason}</p>
      {angelAppUrl && (
        <a
          href={angelAppUrl}
          target="_blank"
          rel="noreferrer"
          className="inline-block text-cyan-400 hover:text-cyan-300 underline"
        >
          Open broker app
        </a>
      )}
    </div>
  )
}

function EmptyNote({ message }) {
  return <p className="py-6 text-center text-sm text-slate-500">{message}</p>
}

export default function ReportsStatementsPanel({ brokerConnected }) {
  const [tab, setTab] = useState('order_history')
  const [reports, setReports] = useState(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')

  const load = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const data = await fetchBrokerReports()
      setReports(data)
      if (!data.connected && data.message) setError(data.message)
    } catch (err) {
      const detail = err.response?.data?.detail
      setError(typeof detail === 'string' ? detail : 'Unable to load broker reports')
      setReports(null)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    if (brokerConnected) load()
  }, [brokerConnected, load])

  const catalog = reports?.catalog || []
  const activeMeta = useMemo(() => catalogEntry(catalog, tab), [catalog, tab])

  const exportSection = (sectionId) => {
    const stamp = new Date().toISOString().slice(0, 10)
    if (sectionId === 'order_history') {
      const rows = reports?.order_history?.orders || []
      downloadCsv(
        `angel-order-history-${stamp}.csv`,
        ['order_id', 'symbol', 'side', 'qty', 'filled_qty', 'price', 'product', 'order_type', 'status', 'updated_at'],
        rows
      )
      return
    }
    if (sectionId === 'trades_and_charges') {
      const rows = reports?.trades_and_charges?.trades || []
      downloadCsv(
        `angel-trades-${stamp}.csv`,
        ['trade_id', 'order_id', 'symbol', 'side', 'qty', 'price', 'product', 'exchange', 'timestamp'],
        rows
      )
      return
    }
    if (sectionId === 'profit_and_loss') {
      const positions = (reports?.profit_and_loss?.positions || []).map((r) => ({
        type: 'position',
        symbol: r.symbol,
        qty: r.qty,
        avg_price: r.avg_price,
        ltp: r.ltp,
        pnl: r.pnl,
        realised: r.realised,
        unrealised: r.unrealised,
        product: r.product,
      }))
      const holdings = (reports?.profit_and_loss?.holdings || []).map((r) => ({
        type: 'holding',
        symbol: r.symbol,
        qty: r.qty,
        avg_price: r.avg_price,
        ltp: r.ltp,
        pnl: r.pnl,
        realised: '',
        unrealised: '',
        product: r.product || 'DELIVERY',
      }))
      downloadCsv(
        `angel-pnl-${stamp}.csv`,
        ['type', 'symbol', 'qty', 'avg_price', 'ltp', 'pnl', 'realised', 'unrealised', 'product'],
        [...positions, ...holdings]
      )
      return
    }
    if (sectionId === 'fund_transactions') {
      const funds = reports?.fund_transactions?.funds || {}
      const rows = Object.entries(funds).map(([key, value]) => ({ field: key, value }))
      downloadCsv(`angel-funds-snapshot-${stamp}.csv`, ['field', 'value'], rows)
    }
  }

  if (!brokerConnected) {
    return (
      <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 sm:p-6 mt-6">
        <h3 className="font-semibold mb-1">Reports & Statements</h3>
        <p className="text-slate-500 text-sm">
          Connect a broker above to load API-backed reports. Ledger, Trading Insights, and
          official statement downloads may remain available only in your broker app.
        </p>
      </section>
    )
  }

  const orders = reports?.order_history?.orders || []
  const trades = reports?.trades_and_charges?.trades || []
  const pnl = reports?.profit_and_loss || {}
  const funds = reports?.fund_transactions?.funds || {}

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 sm:p-6 mt-6">
      <div className="flex flex-wrap items-start justify-between gap-3 mb-4">
        <div>
          <p className="text-xs uppercase tracking-widest text-slate-500">Broker</p>
          <h3 className="font-semibold text-lg">Reports & Statements</h3>
          <p className="text-slate-500 text-sm mt-1">
            Live broker data where the API allows it. Unavailable items are labeled — not fabricated.
          </p>
          {reports?.fetched_at && (
            <p className="text-xs text-slate-500 mt-1">Last synced: {formatTime(reports.fetched_at)}</p>
          )}
        </div>
        <button
          type="button"
          onClick={load}
          disabled={loading}
          className="min-h-[44px] rounded-lg border border-slate-700 px-3 py-2 text-sm hover:bg-slate-800 disabled:opacity-50"
        >
          {loading ? 'Syncing…' : 'Refresh'}
        </button>
      </div>

      {error && <p className="text-sm text-amber-400 mb-4">{error}</p>}

      <div className="flex gap-2 overflow-x-auto pb-2 mb-4 -mx-1 px-1">
        {TABS.map((item) => {
          const meta = catalogEntry(catalog, item.id)
          const unavailable = meta && meta.available === false
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => setTab(item.id)}
              className={`shrink-0 rounded-lg px-3 py-2 text-sm min-h-[40px] ${
                tab === item.id
                  ? 'bg-emerald-600 text-white font-semibold'
                  : 'border border-slate-700 text-slate-400 hover:bg-slate-800'
              }`}
            >
              {item.label}
              {unavailable ? ' · N/A' : ''}
            </button>
          )
        })}
      </div>

      {activeMeta?.note && activeMeta.available !== false && (
        <p className="text-xs text-slate-500 mb-3">{activeMeta.note}</p>
      )}

      {tab === 'statement_ledger' && (
        <UnavailablePanel
          title="Statement (Ledger)"
          reason={
            activeMeta?.reason ||
            'Broker API does not expose ledger statements. Use your broker app.'
          }
          angelAppUrl={reports?.angel_app_url}
        />
      )}

      {tab === 'trading_insights' && (
        <UnavailablePanel
          title="Trading Insights"
          reason={
            activeMeta?.reason ||
            'Trading Insights is app-only and has no public broker API endpoint.'
          }
          angelAppUrl={reports?.angel_app_url}
        />
      )}

      {tab === 'order_history' && (
        <div className="overflow-x-auto">
          <table className="w-full text-sm min-w-[640px]">
            <thead>
              <tr className="text-left text-slate-500 border-b border-slate-800">
                <th className="py-2 pr-3">Symbol</th>
                <th className="py-2 pr-3">Side</th>
                <th className="py-2 pr-3">Qty</th>
                <th className="py-2 pr-3">Filled</th>
                <th className="py-2 pr-3">Price</th>
                <th className="py-2 pr-3">Status</th>
                <th className="py-2">Updated</th>
              </tr>
            </thead>
            <tbody>
              {orders.length === 0 ? (
                <tr>
                  <td colSpan={7}>
                    <EmptyNote message={loading ? 'Loading…' : 'No orders in today’s Angel order book.'} />
                  </td>
                </tr>
              ) : (
                orders.map((row) => (
                  <tr key={`${row.order_id}-${row.updated_at}`} className="border-b border-slate-800/80">
                    <td className="py-2 pr-3 font-medium">{row.symbol}</td>
                    <td className={`py-2 pr-3 ${row.side === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>
                      {row.side}
                    </td>
                    <td className="py-2 pr-3">{row.qty}</td>
                    <td className="py-2 pr-3">{row.filled_qty}</td>
                    <td className="py-2 pr-3 font-mono">{formatMoney(row.price)}</td>
                    <td className="py-2 pr-3">{row.status}</td>
                    <td className="py-2 text-xs text-slate-400">{formatTime(row.updated_at)}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {tab === 'trades_and_charges' && (
        <div className="space-y-4">
          {reports?.trades_and_charges?.charges_available && reports.trades_and_charges.charges_summary && (
            <div className="rounded-lg border border-slate-700 bg-slate-950/40 px-3 py-3 text-sm grid gap-2 sm:grid-cols-2">
              <p>
                Estimated total charges:{' '}
                <span className="font-mono text-slate-200">
                  {formatMoney(reports.trades_and_charges.charges_summary.total_charges)}
                </span>
              </p>
              <p>
                Trade value:{' '}
                <span className="font-mono text-slate-200">
                  {formatMoney(reports.trades_and_charges.charges_summary.trade_value)}
                </span>
              </p>
            </div>
          )}
          {reports?.trades_and_charges?.charges_message && (
            <p className="text-xs text-slate-500">{reports.trades_and_charges.charges_message}</p>
          )}
          <div className="overflow-x-auto">
            <table className="w-full text-sm min-w-[640px]">
              <thead>
                <tr className="text-left text-slate-500 border-b border-slate-800">
                  <th className="py-2 pr-3">Symbol</th>
                  <th className="py-2 pr-3">Side</th>
                  <th className="py-2 pr-3">Qty</th>
                  <th className="py-2 pr-3">Price</th>
                  <th className="py-2 pr-3">Product</th>
                  <th className="py-2">Time</th>
                </tr>
              </thead>
              <tbody>
                {trades.length === 0 ? (
                  <tr>
                    <td colSpan={6}>
                      <EmptyNote message={loading ? 'Loading…' : 'No trades in today’s Angel trade book.'} />
                    </td>
                  </tr>
                ) : (
                  trades.map((row) => (
                    <tr key={`${row.trade_id}-${row.timestamp}`} className="border-b border-slate-800/80">
                      <td className="py-2 pr-3 font-medium">{row.symbol}</td>
                      <td className={`py-2 pr-3 ${row.side === 'BUY' ? 'text-emerald-400' : 'text-rose-400'}`}>
                        {row.side}
                      </td>
                      <td className="py-2 pr-3">{row.qty}</td>
                      <td className="py-2 pr-3 font-mono">{formatMoney(row.price)}</td>
                      <td className="py-2 pr-3">{row.product}</td>
                      <td className="py-2 text-xs text-slate-400">{formatTime(row.timestamp)}</td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'profit_and_loss' && (
        <div className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3 text-sm">
            <div className="rounded-lg border border-slate-700 bg-slate-950/40 px-3 py-3">
              <p className="text-slate-500 text-xs">Day positions P&L</p>
              <p className={`font-mono mt-1 ${(pnl.positions_pnl || 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {formatMoney(pnl.positions_pnl)}
              </p>
            </div>
            <div className="rounded-lg border border-slate-700 bg-slate-950/40 px-3 py-3">
              <p className="text-slate-500 text-xs">Holdings P&L</p>
              <p className={`font-mono mt-1 ${(pnl.holdings_pnl || 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {formatMoney(pnl.holdings_pnl)}
              </p>
            </div>
            <div className="rounded-lg border border-slate-700 bg-slate-950/40 px-3 py-3">
              <p className="text-slate-500 text-xs">Combined (live)</p>
              <p className={`font-mono mt-1 ${(pnl.total_pnl || 0) >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                {formatMoney(pnl.total_pnl)}
              </p>
            </div>
          </div>
          <div className="overflow-x-auto">
            <p className="text-xs uppercase tracking-widest text-slate-500 mb-2">Positions</p>
            <table className="w-full text-sm min-w-[560px] mb-4">
              <thead>
                <tr className="text-left text-slate-500 border-b border-slate-800">
                  <th className="py-2 pr-3">Symbol</th>
                  <th className="py-2 pr-3">Qty</th>
                  <th className="py-2 pr-3">Realised</th>
                  <th className="py-2 pr-3">Unrealised</th>
                  <th className="py-2">P&L</th>
                </tr>
              </thead>
              <tbody>
                {(pnl.positions || []).length === 0 ? (
                  <tr>
                    <td colSpan={5}>
                      <EmptyNote message="No day positions with P&L." />
                    </td>
                  </tr>
                ) : (
                  (pnl.positions || []).map((row) => (
                    <tr key={`${row.symbol}-${row.product}-pos`} className="border-b border-slate-800/80">
                      <td className="py-2 pr-3 font-medium">{row.symbol}</td>
                      <td className="py-2 pr-3">{row.qty}</td>
                      <td className="py-2 pr-3 font-mono">{formatMoney(row.realised)}</td>
                      <td className="py-2 pr-3 font-mono">{formatMoney(row.unrealised)}</td>
                      <td className={`py-2 font-mono ${row.pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                        {formatMoney(row.pnl)}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
            <p className="text-xs uppercase tracking-widest text-slate-500 mb-2">Holdings</p>
            <table className="w-full text-sm min-w-[560px]">
              <thead>
                <tr className="text-left text-slate-500 border-b border-slate-800">
                  <th className="py-2 pr-3">Symbol</th>
                  <th className="py-2 pr-3">Qty</th>
                  <th className="py-2 pr-3">Avg</th>
                  <th className="py-2 pr-3">LTP</th>
                  <th className="py-2">P&L</th>
                </tr>
              </thead>
              <tbody>
                {(pnl.holdings || []).length === 0 ? (
                  <tr>
                    <td colSpan={5}>
                      <EmptyNote message="No holdings." />
                    </td>
                  </tr>
                ) : (
                  (pnl.holdings || []).map((row) => (
                    <tr key={`${row.symbol}-hold`} className="border-b border-slate-800/80">
                      <td className="py-2 pr-3 font-medium">{row.symbol}</td>
                      <td className="py-2 pr-3">{row.qty}</td>
                      <td className="py-2 pr-3 font-mono">{formatMoney(row.avg_price)}</td>
                      <td className="py-2 pr-3 font-mono">{formatMoney(row.ltp)}</td>
                      <td className={`py-2 font-mono ${row.pnl >= 0 ? 'text-emerald-400' : 'text-rose-400'}`}>
                        {formatMoney(row.pnl)}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === 'fund_transactions' && (
        <div className="space-y-3">
          <p className="text-xs text-slate-500">
            {reports?.fund_transactions?.message ||
              'Historical fund transactions are not in the broker API. Showing current RMS snapshot.'}
          </p>
          {Object.keys(funds).length === 0 ? (
            <EmptyNote message={loading ? 'Loading…' : 'No funds snapshot available.'} />
          ) : (
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {[
                ['availablecash', 'Available cash'],
                ['net', 'Net'],
                ['utiliseddebits', 'Utilised debits'],
                ['utilisedpayout', 'Utilised payout'],
                ['collateral', 'Collateral'],
                ['m2mrealized', 'M2M realised'],
                ['m2munrealized', 'M2M unrealised'],
              ].map(([key, label]) =>
                funds[key] !== undefined && funds[key] !== null && funds[key] !== '' ? (
                  <div key={key} className="rounded-lg border border-slate-700 bg-slate-950/40 px-3 py-3 text-sm">
                    <p className="text-slate-500 text-xs">{label}</p>
                    <p className="font-mono mt-1 text-slate-200">{formatMoney(funds[key])}</p>
                  </div>
                ) : null
              )}
            </div>
          )}
        </div>
      )}

      {tab === 'download_reports' && (
        <div className="space-y-3">
          <p className="text-sm text-slate-400">
            {reports?.downloads?.message ||
              'Official statement PDFs are app-only. Export CSV for API-backed sections.'}
          </p>
          <div className="grid gap-2 sm:grid-cols-2">
            {[
              { id: 'order_history', label: 'Order history (today) CSV' },
              { id: 'trades_and_charges', label: 'Trades (today) CSV' },
              { id: 'profit_and_loss', label: 'P&L (positions + holdings) CSV' },
              { id: 'fund_transactions', label: 'Funds snapshot CSV' },
            ].map((item) => (
              <button
                key={item.id}
                type="button"
                disabled={!reports?.connected || loading}
                onClick={() => exportSection(item.id)}
                className="min-h-[44px] rounded-lg border border-slate-700 px-3 py-2.5 text-sm text-left hover:bg-slate-800 disabled:opacity-50"
              >
                {item.label}
              </button>
            ))}
          </div>
          {reports?.angel_app_url && (
            <a
              href={reports.angel_app_url}
              target="_blank"
              rel="noreferrer"
              className="inline-block text-sm text-cyan-400 hover:text-cyan-300 underline"
            >
              Download official statements in broker app
            </a>
          )}
        </div>
      )}
    </section>
  )
}
