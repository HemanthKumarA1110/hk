import api, { fetchStreamStatus, startMarketStream } from '../api'

const DESK_TIMEOUT_MS = 90000

/** @param {string} instrument */
export function fetchScalpingDesk(instrument) {
  return api.get(`/strategies/scalping/desk/${instrument}`, { timeout: DESK_TIMEOUT_MS }).then((res) => res.data)
}

/** @param {string} instrument */
export function evaluateScalpingDesk(instrument) {
  return api.post(`/strategies/scalping/desk/${instrument}/evaluate`, null, { timeout: DESK_TIMEOUT_MS }).then((res) => res.data)
}

/** @param {string} instrument @param {object} config */
export function saveScalpingDeskConfig(instrument, config) {
  return api.put(`/strategies/scalping/desk/${instrument}/config`, config).then((res) => res.data)
}

/** @param {string} instrument @param {boolean} enabled */
export function toggleScalpingAutoTrading(instrument, enabled) {
  return api.post(`/strategies/scalping/desk/${instrument}/auto-trading`, { enabled }).then((res) => res.data)
}

/** Start a fresh auto-trade session — prior count/PnL history stops counting toward guards. @param {string} instrument */
export function refreshScalpingSession(instrument) {
  return api.post(`/strategies/scalping/desk/${instrument}/refresh-session`).then((res) => res.data)
}

/** @param {string} instrument @param {object} payload */
export function runScalpingBacktest(instrument, payload) {
  return api.post(`/strategies/scalping/desk/${instrument}/backtest`, payload, { timeout: 60000 }).then((res) => res.data)
}

/** @param {string} instrument @param {string} jobId */
export function pollDeskBacktest(instrument, jobId) {
  return api.get(`/strategies/scalping/desk/${instrument}/backtest/${jobId}`, { timeout: 30000 }).then((res) => res.data)
}

/** @param {string} instrument @param {object} summary */
export function optimizeScalpingStrategy(instrument, summary) {
  return api.post(`/strategies/scalping/desk/${instrument}/optimize`, { backtest_summary: summary }).then((res) => res.data)
}

/** @param {string} instrument @param {{ apply?: boolean, days?: number }} [payload] */
export function runWeeklyParameterTune(instrument, payload = {}) {
  return api.post(`/strategies/scalping/desk/${instrument}/weekly-tune`, payload).then((res) => res.data)
}

/**
 * Start market stream only when it is already desired/ON, or return current status.
 * Never force-starts — Live Market Engine is opt-in from Overview.
 */
export async function ensureMarketStream() {
  const status = await fetchStreamStatus().catch(() => null)
  if (status?.connected) return status
  if (status?.desired || status?.enabled) {
    return startMarketStream().catch(() => status)
  }
  return status
}

export function fetchTradingMode() {
  return api.get('/strategies/trading-mode').then((res) => res.data)
}

/** @param {'live' | 'paper'} mode @param {boolean} [confirmLive] */
export function setTradingMode(mode, confirmLive = false) {
  return api.post('/strategies/trading-mode', { mode, confirm_live: confirmLive }).then((res) => res.data)
}

export function fetchPaperSummary() {
  return api.get('/strategies/paper/summary').then((res) => res.data)
}

export function savePaperConfig(config) {
  return api.put('/strategies/paper/config', config).then((res) => res.data)
}

export function wsMarketUrl() {
  const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws'
  return `${protocol}://${window.location.host}/api/v1/market/ws`
}
