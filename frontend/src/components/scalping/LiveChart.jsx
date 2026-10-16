import { useEffect, useRef } from 'react'
import { createChart } from 'lightweight-charts'

function chartHeightForWidth(width) {
  if (width < 400) return 220
  if (width < 640) return 280
  return 360
}

/**
 * Live candlestick chart with 1m/3m toggle.
 * @param {{ candles: object[], timeframe: string, height?: number }} props
 */
export default function LiveChart({ candles = [], timeframe = '1m', height }) {
  const containerRef = useRef(null)
  const chartRef = useRef(null)
  const seriesRef = useRef(null)

  useEffect(() => {
    if (!containerRef.current) return undefined
    const el = containerRef.current
    const initialH = height ?? chartHeightForWidth(el.clientWidth || 360)
    const chart = createChart(el, {
      width: el.clientWidth,
      height: initialH,
      layout: { background: { color: '#0f172a' }, textColor: '#94a3b8' },
      grid: { vertLines: { color: '#1e293b' }, horzLines: { color: '#1e293b' } },
      timeScale: { timeVisible: true, secondsVisible: false },
      rightPriceScale: { borderVisible: false },
      handleScroll: { vertTouchDrag: false },
    })
    const series = chart.addCandlestickSeries({
      upColor: '#10b981',
      downColor: '#f43f5e',
      borderVisible: false,
      wickUpColor: '#10b981',
      wickDownColor: '#f43f5e',
    })
    chartRef.current = chart
    seriesRef.current = series

    const syncSize = () => {
      if (!containerRef.current || !chartRef.current) return
      const w = containerRef.current.clientWidth
      const h = height ?? chartHeightForWidth(w)
      chartRef.current.applyOptions({ width: w, height: h })
    }
    syncSize()

    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(syncSize) : null
    ro?.observe(el)
    window.addEventListener('resize', syncSize)
    return () => {
      window.removeEventListener('resize', syncSize)
      ro?.disconnect()
      chart.remove()
      chartRef.current = null
      seriesRef.current = null
    }
  }, [height])

  useEffect(() => {
    if (!seriesRef.current || !candles.length) return
    const data = candles.map((c, i) => ({
      time: Math.floor(Date.parse(c.timestamp || c.candle_ts || Date.now()) / 1000) || i + 1,
      open: Number(c.open),
      high: Number(c.high),
      low: Number(c.low),
      close: Number(c.close),
    }))
    seriesRef.current.setData(data)
    chartRef.current?.timeScale().fitContent()
  }, [candles, timeframe])

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 sm:p-4 min-w-0 max-w-full overflow-hidden">
      <div className="flex items-center justify-between gap-2 mb-3 min-w-0">
        <h3 className="font-semibold truncate">Live Chart · {timeframe}</h3>
        <span className="text-xs text-slate-500 shrink-0">{candles.length} bars</span>
      </div>
      <div ref={containerRef} className="w-full min-w-0 max-w-full overflow-hidden" />
      {candles.length === 0 && (
        <p className="text-xs text-slate-500 mt-2">Waiting for candle data from broker stream…</p>
      )}
    </div>
  )
}
