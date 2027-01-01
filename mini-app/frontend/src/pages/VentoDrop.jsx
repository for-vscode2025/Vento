import { useState } from 'react'
import { dropApi } from '../api'
import PageHeader from '../components/PageHeader'

const glass = {
  background: 'rgba(255,255,255,0.08)',
  backdropFilter: 'blur(24px) saturate(160%)',
  WebkitBackdropFilter: 'blur(24px) saturate(160%)',
  border: '1px solid rgba(255,255,255,0.14)',
  borderRadius: '24px',
  boxShadow: '0 8px 32px rgba(0,0,0,0.25)',
}

const inputStyle = {
  width: '100%',
  padding: '14px 16px',
  fontSize: '20px',
  letterSpacing: '0.35em',
  textAlign: 'center',
  color: '#fff',
  background: 'rgba(255,255,255,0.06)',
  border: '1px solid rgba(255,255,255,0.16)',
  borderRadius: '16px',
  outline: 'none',
  boxSizing: 'border-box',
}

export default function VentoDrop() {
  const [code, setCode] = useState('')
  const [pin, setPin] = useState('')
  const [meta, setMeta] = useState(null)
  const [loading, setLoading] = useState(false)
  const [unlocking, setUnlocking] = useState(false)
  const [error, setError] = useState(null)
  const [success, setSuccess] = useState(null)

  const cleanCode = code.replace(/\D/g, '').slice(0, 6)
  const cleanPin = pin.replace(/\D/g, '').slice(0, 4)

  async function lookup() {
    if (cleanCode.length !== 6) {
      setError('6 xonali Drop kodini kiriting')
      return
    }
    setLoading(true)
    setError(null)
    setSuccess(null)
    setMeta(null)
    try {
      const { data } = await dropApi.meta(cleanCode)
      setMeta(data)
    } catch (e) {
      setError(e?.response?.data?.detail || 'Drop topilmadi yoki muddati o\'tgan')
    } finally {
      setLoading(false)
    }
  }

  async function unlock() {
    if (cleanCode.length !== 6 || cleanPin.length !== 4) {
      setError('Kod (6) va PIN (4) to\'liq kiriting')
      return
    }
    setUnlocking(true)
    setError(null)
    setSuccess(null)
    try {
      const { data } = await dropApi.unlock(cleanCode, cleanPin)
      setSuccess(data?.burned
        ? '✅ Fayl Telegram chatingizga yuborildi (bir martalik drop o\'chirildi).'
        : '✅ Fayl Telegram chatingizga yuborildi!')
      setMeta(null)
      setPin('')
    } catch (e) {
      const detail = e?.response?.data?.detail || 'Xatolik yuz berdi'
      setError(detail)
    } finally {
      setUnlocking(false)
    }
  }

  return (
    <div style={{ padding: '16px', maxWidth: '520px', margin: '0 auto' }}>
      <PageHeader title="VentoDrop" subtitle="Xavfsiz bulut clipboard" />

      <div style={{ ...glass, padding: '24px 20px', marginTop: '12px' }}>
        <div style={{ fontSize: '40px', textAlign: 'center', marginBottom: '8px' }}>📦</div>
        <div style={{ textAlign: 'center', color: 'rgba(255,255,255,0.75)', fontSize: '14px', marginBottom: '20px' }}>
          6 xonali kod va 4 xonali PIN bilan fayl yoki matnni oling
        </div>

        <label style={{ color: 'rgba(255,255,255,0.8)', fontSize: '13px', display: 'block', marginBottom: '6px' }}>
          Drop kodi (6 xonali)
        </label>
        <input
          style={inputStyle}
          inputMode="numeric"
          maxLength={6}
          placeholder="••••••"
          value={cleanCode}
          onChange={(e) => setCode(e.target.value)}
        />

        <div style={{ height: '14px' }} />

        <label style={{ color: 'rgba(255,255,255,0.8)', fontSize: '13px', display: 'block', marginBottom: '6px' }}>
          PIN (4 xonali)
        </label>
        <input
          style={inputStyle}
          inputMode="numeric"
          maxLength={4}
          placeholder="••••"
          value={cleanPin}
          onChange={(e) => setPin(e.target.value)}
        />

        {error && (
          <div style={{ marginTop: '14px', padding: '10px 14px', borderRadius: '12px', background: 'rgba(255,80,80,0.15)', border: '1px solid rgba(255,80,80,0.3)', color: '#ffb4b4', fontSize: '14px' }}>
            {error}
          </div>
        )}
        {success && (
          <div style={{ marginTop: '14px', padding: '10px 14px', borderRadius: '12px', background: 'rgba(80,255,140,0.15)', border: '1px solid rgba(80,255,140,0.3)', color: '#a8ffc8', fontSize: '14px' }}>
            {success}
          </div>
        )}

        {meta && (
          <div style={{ marginTop: '14px', padding: '12px 14px', borderRadius: '14px', background: 'rgba(255,255,255,0.06)', border: '1px solid rgba(255,255,255,0.12)', fontSize: '14px', color: 'rgba(255,255,255,0.85)' }}>
            📁 <b>Tur:</b> {meta.media_type}<br />
            📄 <b>Fayl:</b> {meta.file_name || '—'}<br />
            📏 <b>Hajmi:</b> {meta.file_size ? `${meta.file_size} bayt` : '—'}<br />
            ⏱ <b>Muddati:</b> {meta.expires_at ? new Date(meta.expires_at * 1000).toLocaleString('uz-UZ') : '—'}
          </div>
        )}

        <div style={{ display: 'flex', gap: '10px', marginTop: '20px' }}>
          <button
            onClick={lookup}
            disabled={loading || unlocking}
            style={{
              flex: 1, padding: '14px', borderRadius: '16px', border: 'none',
              background: 'rgba(255,255,255,0.12)', color: '#fff', fontSize: '15px', fontWeight: 600,
              cursor: 'pointer', backdropFilter: 'blur(12px)',
            }}
          >
            {loading ? '⏳ Qidirilmoqda...' : '🔍 Kodni tekshirish'}
          </button>
          <button
            onClick={unlock}
            disabled={loading || unlocking}
            style={{
              flex: 1, padding: '14px', borderRadius: '16px', border: 'none',
              background: 'linear-gradient(135deg, #6a5cff, #9b6bff)', color: '#fff', fontSize: '15px', fontWeight: 700,
              cursor: 'pointer', boxShadow: '0 6px 20px rgba(106,92,255,0.4)',
            }}
          >
            {unlocking ? '⏳ Ochilmoqda...' : '🔓 Ochish'}
          </button>
        </div>

        <div style={{ marginTop: '16px', fontSize: '12px', color: 'rgba(255,255,255,0.5)', textAlign: 'center' }}>
          Fayl diskka saqlanmaydi — Telegram file_id orqali to'g'ridan-to'g'ri chatingizga yetkaziladi.
          3 marta noto'g'ri PIN → drop o'chadi.
        </div>
      </div>
    </div>
  )
}
