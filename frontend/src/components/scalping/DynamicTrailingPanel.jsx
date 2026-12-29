/** Dynamic trailing stop. Off until switched on. Does not change entries. */
export default function DynamicTrailingPanel({
  config,
  onChange,
  title = 'Premium trail for Nifty and Bank Nifty',
  description = 'Long CE and PE only. The stop ratchets up from the option premium and never moves down. Leave this off until you have checked it in paper mode.',
  atrPriceLabel = 'premium',
  atrIndexLabel = 'index',
}) {
  const trail = config?.dynamic_trailing || {}
  const enabled = Boolean(config?.dynamic_trailing_enabled)

  function patch(next) {
    onChange?.({ ...config, dynamic_trailing: { ...trail, ...next } })
  }

  return (
    <section className="rounded-xl border border-slate-800 p-4 space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs uppercase tracking-widest text-sky-300">Dynamic trailing stop</p>
          <h3 className="font-semibold">{title}</h3>
          <p className="text-xs text-slate-400">{description}</p>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={enabled}
          onClick={() => onChange?.({ ...config, dynamic_trailing_enabled: !enabled })}
          className="flex items-center gap-3 rounded-full border border-slate-700 bg-slate-950 px-2 py-1.5"
        >
          <span className={`relative h-7 w-12 rounded-full transition-colors ${enabled ? 'bg-emerald-500' : 'bg-rose-600'}`}>
            <span className={`absolute top-0.5 h-6 w-6 rounded-full bg-white transition-transform ${enabled ? 'translate-x-5' : 'translate-x-0.5'}`} />
          </span>
          <span className={`pr-2 text-sm font-semibold ${enabled ? 'text-emerald-400' : 'text-rose-400'}`}>
            {enabled ? 'Enabled' : 'Disabled'}
          </span>
        </button>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4 text-sm">
        <Field label="Initial SL %" value={trail.initial_sl_pct ?? 10} onChange={(value) => patch({ initial_sl_pct: value })} />
        <Field label="Activate at profit %" value={trail.activation_pct ?? 10} onChange={(value) => patch({ activation_pct: value })} />
        <Field label="Lock profit %" value={trail.profit_lock_pct ?? 0} onChange={(value) => patch({ profit_lock_pct: value })} />
        <Field label="Trail distance %" value={trail.trail_pct ?? 8} onChange={(value) => patch({ trail_pct: value })} />
        <Field label="Tight distance %" value={trail.tight_trail_pct ?? 5} onChange={(value) => patch({ tight_trail_pct: value })} />
        <Field label="Trail points" value={trail.trail_points ?? 8} onChange={(value) => patch({ trail_points: value })} />
        <Field label="ATR multiple" value={trail.atr_multiplier ?? 1} onChange={(value) => patch({ atr_multiplier: value })} />
        <label>
          <span className="block text-xs uppercase tracking-wide text-slate-500">Method</span>
          <select
            value={trail.method || 'percentage'}
            onChange={(event) => patch({ method: event.target.value })}
            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2"
          >
            <option value="percentage">Percentage</option>
            <option value="points">Fixed points</option>
            <option value="atr">ATR</option>
            <option value="hybrid">Hybrid</option>
          </select>
        </label>
      </div>
      <div className="flex flex-wrap gap-2 text-sm">
        <button type="button" className="rounded-lg border border-slate-700 px-3 py-2" onClick={() => patch({ momentum_tightening: !trail.momentum_tightening })}>
          Momentum tightening: {trail.momentum_tightening === false ? 'off' : 'on'}
        </button>
        <button type="button" className="rounded-lg border border-slate-700 px-3 py-2" onClick={() => patch({ fixed_target_enabled: trail.fixed_target_enabled === false })}>
          Fixed target: {trail.fixed_target_enabled === false ? 'off' : 'on'}
        </button>
        <button type="button" className="rounded-lg border border-slate-700 px-3 py-2" onClick={() => patch({ atr_source: trail.atr_source === 'underlying' ? 'premium' : 'underlying' })}>
          ATR source: {trail.atr_source === 'underlying' ? atrIndexLabel : atrPriceLabel}
        </button>
      </div>
    </section>
  )
}

function Field({ label, value, onChange }) {
  return (
    <label>
      <span className="block text-xs uppercase tracking-wide text-slate-500">{label}</span>
      <input
        type="number"
        min="0"
        step="0.1"
        value={value}
        onChange={(event) => onChange(Number(event.target.value))}
        className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2"
      />
    </label>
  )
}
