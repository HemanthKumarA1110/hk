/** Extract displayable available margin from broker funds API response. */
export function formatAvailableMargin(funds, brokerStatus) {
  if (!brokerStatus?.connected) {
    return { text: 'Connect broker', tone: 'muted' }
  }

  if (brokerStatus?.needs_reconnect || brokerStatus?.session_valid === false) {
    return { text: 'Reconnect broker', tone: 'muted' }
  }

  if (funds?.status === false && funds?.message) {
    const msg = String(funds.message).toLowerCase()
    if (msg.includes('rate limit') || msg.includes('exceeding access rate')) {
      return { text: 'Rate limited — wait 1 min', tone: 'muted' }
    }
    if (msg.includes('reconnect') || msg.includes('session expired') || msg.includes('token')) {
      return { text: 'Reconnect broker', tone: 'muted' }
    }
    return { text: 'Unavailable', tone: 'muted' }
  }

  const data = funds?.data || {}
  // Prefer live broker available cash; fall back to other RMS margin fields.
  const cash =
    data.availablecash ??
    data.availableCash ??
    data.availablemargin ??
    data.availableMargin ??
    data.availablelimitmargin ??
    data.availableLimitMargin ??
    data.CashMarginAvailable ??
    data.Net ??
    data.net ??
    data.NotionalCash ??
    data.CollateralValue

  if (cash !== undefined && cash !== null && cash !== '') {
    const amount = Number(cash)
    if (!Number.isNaN(amount)) {
      return { text: `₹${amount.toLocaleString('en-IN')}`, tone: 'good', amount }
    }
  }

  if (funds === null) {
    return { text: 'Loading…', tone: 'muted' }
  }

  return { text: 'Unavailable', tone: 'muted' }
}
