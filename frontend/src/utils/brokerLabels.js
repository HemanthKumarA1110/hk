/** Display helpers for multi-broker UI copy. */

export const BROKER_LABELS = {
  angel_one: 'Angel One',
  kotak_neo: 'Kotak Neo',
}

export function brokerLabel(brokerId) {
  const id = String(brokerId || '')
    .trim()
    .toLowerCase()
    .replace(/-/g, '_')
  if (!id) return 'broker'
  return BROKER_LABELS[id] || id.replace(/_/g, ' ')
}

/** Prefer active_broker, then broker, from /broker/status payload. */
export function brokerLabelFromStatus(status) {
  return brokerLabel(status?.active_broker || status?.broker)
}

export function connectBrokerCta(status) {
  const name = brokerLabelFromStatus(status)
  if (status?.credentials_configured) return `Update ${name}`
  return `Connect ${name}`
}
