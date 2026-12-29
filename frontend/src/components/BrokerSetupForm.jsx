import { useEffect, useMemo, useState } from 'react'
import {
  connectBroker,
  fetchBrokerCatalog,
  fetchBrokerStatus,
  fetchMe,
  login,
  saveBrokerCredentials,
  selectBroker,
} from '../api'

const EMPTY_FORM = {
  username: 'admin',
  password: 'Admin@12345',
  api_key: '',
  client_code: '',
  broker_password: '',
  totp_secret: '',
  mobile_number: '',
}

const FALLBACK_CATALOG = [
  {
    id: 'angel_one',
    label: 'Angel One',
    fields: [
      { key: 'api_key', label: 'API key', type: 'password', required: true },
      { key: 'client_code', label: 'Client code', type: 'text', required: true },
      { key: 'password', label: 'Broker password / PIN', type: 'password', required: true },
      { key: 'totp_secret', label: 'TOTP secret', type: 'password', required: true },
    ],
  },
  {
    id: 'kotak_neo',
    label: 'Kotak Neo',
    fields: [
      { key: 'api_key', label: 'Consumer / access token', type: 'password', required: true },
      { key: 'client_code', label: 'UCC (client code)', type: 'text', required: true },
      { key: 'mobile_number', label: 'Mobile number', type: 'text', required: true },
      { key: 'password', label: 'MPIN', type: 'password', required: true },
      { key: 'totp_secret', label: 'TOTP secret', type: 'password', required: true },
    ],
  },
]

function formKeyForField(fieldKey) {
  if (fieldKey === 'password') return 'broker_password'
  return fieldKey
}

function buildCredentialPayload(form, brokerId, fields, { partial = false } = {}) {
  const payload = { broker: brokerId }
  for (const field of fields) {
    const formKey = formKeyForField(field.key)
    let value = form[formKey]
    if (field.key === 'totp_secret') value = String(value || '').replace(/\s/g, '').toUpperCase()
    else if (typeof value === 'string') value = value.trim()
    if (value) payload[field.key] = value
  }
  if (!partial) {
    const full = { broker: brokerId }
    for (const field of fields) {
      const formKey = formKeyForField(field.key)
      let value = form[formKey]
      if (field.key === 'totp_secret') value = String(value || '').replace(/\s/g, '').toUpperCase()
      else if (typeof value === 'string') value = value.trim()
      full[field.key] = value || ''
    }
    return full
  }
  return payload
}

export default function BrokerSetupForm({
  onSuccess,
  onCancel,
  showLoginFields = true,
  compact = false,
  credentialsConfigured = false,
  clientCode = null,
  initialBroker = 'angel_one',
}) {
  const [catalog, setCatalog] = useState(FALLBACK_CATALOG)
  const [brokerId, setBrokerId] = useState(initialBroker || 'angel_one')
  const [form, setForm] = useState(EMPTY_FORM)
  const [error, setError] = useState('')
  const [brokerStatus, setBrokerStatus] = useState(null)
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    fetchBrokerCatalog()
      .then((data) => {
        if (Array.isArray(data?.brokers) && data.brokers.length) setCatalog(data.brokers)
      })
      .catch(() => null)
  }, [])

  useEffect(() => {
    if (initialBroker) setBrokerId(initialBroker)
  }, [initialBroker])

  const brokerMeta = useMemo(
    () => catalog.find((row) => row.id === brokerId) || catalog[0] || FALLBACK_CATALOG[0],
    [catalog, brokerId],
  )
  const fields = brokerMeta?.fields || FALLBACK_CATALOG[0].fields

  const onChange = (event) => {
    setForm((prev) => ({ ...prev, [event.target.name]: event.target.value }))
  }

  const ensureLoggedIn = async () => {
    if (localStorage.getItem('access_token')) {
      return fetchMe()
    }
    const tokens = await login(form.username, form.password)
    localStorage.setItem('access_token', tokens.access_token)
    localStorage.setItem('refresh_token', tokens.refresh_token)
    return fetchMe()
  }

  const handleBrokerSetup = async (event) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    setBrokerStatus(null)
    try {
      const profile = await ensureLoggedIn()
      const payload = buildCredentialPayload(form, brokerId, fields, { partial: credentialsConfigured })
      const credentialKeys = Object.keys(payload).filter((k) => k !== 'broker')
      if (credentialsConfigured && credentialKeys.length === 0) {
        setError('Enter at least one field to update, or cancel and use Connect.')
        return
      }
      if (!credentialsConfigured) {
        const missing = fields.filter((f) => f.required && !payload[f.key])
        if (missing.length) {
          setError(`Required: ${missing.map((f) => f.label).join(', ')}`)
          return
        }
      }
      await saveBrokerCredentials(payload)
      await selectBroker(brokerId)
      const connectResult = await connectBroker(brokerId)
      const status = await fetchBrokerStatus()
      const merged = { ...status, ...connectResult }
      setBrokerStatus(merged)

      if (!merged.connected) {
        setError(merged.error || `${brokerMeta.label} connection failed. Check credentials and TOTP secret.`)
        return
      }

      onSuccess?.(profile, merged)
    } catch (err) {
      const detail = err.response?.data?.detail
      if (detail === 'Not authenticated') {
        setError('Session expired. Enter your platform login above and try again.')
      } else if (Array.isArray(detail)) {
        setError(detail.map((d) => d.msg || d).join('; ') || 'Broker setup failed')
      } else {
        setError(typeof detail === 'string' ? detail : 'Broker setup failed')
      }
    } finally {
      setBusy(false)
    }
  }

  const inputClass = compact
    ? 'mt-1 w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2 text-sm'
    : 'mt-1 w-full rounded-lg bg-slate-950 border border-slate-700 px-3 py-2'

  const fieldRequired = !credentialsConfigured
  const keepHint = credentialsConfigured ? ' · leave blank to keep saved value' : ''

  return (
    <form onSubmit={handleBrokerSetup} className="space-y-3">
      <label className="block text-sm">
        Broker
        <select
          name="broker"
          value={brokerId}
          onChange={(e) => setBrokerId(e.target.value)}
          className={inputClass}
        >
          {catalog.map((row) => (
            <option key={row.id} value={row.id}>
              {row.label}
              {row.supports_live_stream === false ? ' (orders only)' : ''}
            </option>
          ))}
        </select>
      </label>

      {credentialsConfigured && (
        <p className="text-xs text-slate-400 bg-slate-950/60 border border-slate-700/60 rounded-lg px-3 py-2">
          Updating saved {brokerMeta.label} credentials
          {clientCode ? ` for ${clientCode}` : ''}. Secrets are never shown — fill only fields you want to
          change.
        </p>
      )}

      {showLoginFields && !localStorage.getItem('access_token') && (
        <p className="text-xs text-amber-300/90 bg-amber-500/10 border border-amber-500/20 rounded-lg px-3 py-2">
          Platform login is required first. Your admin username/password below will be used to authenticate
          the API before saving broker credentials.
        </p>
      )}

      {showLoginFields && !localStorage.getItem('access_token') && (
        <>
          <label className="block text-sm">
            Platform username
            <input name="username" value={form.username} onChange={onChange} className={inputClass} />
          </label>
          <label className="block text-sm">
            Platform password
            <input
              type="password"
              name="password"
              value={form.password}
              onChange={onChange}
              className={inputClass}
            />
          </label>
        </>
      )}

      {fields.map((field) => {
        const name = formKeyForField(field.key)
        const type = field.type === 'password' ? 'password' : 'text'
        return (
          <label key={field.key} className="block text-sm">
            {field.label}
            {keepHint}
            {field.help ? <span className="block text-xs text-slate-500 mt-0.5">{field.help}</span> : null}
            <input
              name={name}
              type={type}
              autoComplete="off"
              value={form[name] || ''}
              onChange={onChange}
              className={inputClass}
              required={fieldRequired && field.required}
              minLength={
                fieldRequired && field.key === 'api_key'
                  ? 8
                  : fieldRequired && field.key === 'totp_secret'
                    ? 16
                    : undefined
              }
              placeholder={credentialsConfigured ? '•••••••• (unchanged)' : ''}
            />
          </label>
        )
      })}

      {error && <p className="text-rose-400 text-sm">{error}</p>}
      {brokerStatus?.connected && (
        <p className="text-emerald-400 text-sm">
          Connected as {brokerStatus.client_code}
          {brokerStatus.broker ? ` · ${brokerStatus.broker}` : ''}
          {brokerStatus.expires_at
            ? ` · session until ${new Date(brokerStatus.expires_at).toLocaleString()}`
            : ''}
        </p>
      )}
      {brokerStatus && !brokerStatus.connected && brokerStatus.error && (
        <p className="text-amber-400 text-sm text-xs">{brokerStatus.error}</p>
      )}

      <div className="flex gap-2">
        <button
          type="submit"
          disabled={busy}
          className="flex-1 rounded-lg bg-cyan-500 hover:bg-cyan-400 text-slate-950 font-semibold py-2.5 disabled:opacity-50"
        >
          {busy ? 'Saving…' : credentialsConfigured ? 'Update & Connect' : 'Save & Connect Broker'}
        </button>
        {onCancel && (
          <button
            type="button"
            onClick={onCancel}
            disabled={busy}
            className="rounded-lg border border-slate-600 px-4 py-2 text-sm hover:bg-slate-800 disabled:opacity-50"
          >
            Cancel
          </button>
        )}
      </div>
    </form>
  )
}
