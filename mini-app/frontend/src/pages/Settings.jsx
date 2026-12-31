import { useState, useEffect, useCallback } from 'react'
import { settingsApi } from '../api'
import PageHeader from '../components/PageHeader'
import { THEMES, THEME_ORDER, getTheme, applyTheme } from '../themes'
import { ShieldIcon, SnowIcon, CalendarIcon, CheckIcon, LinkIcon, CrownIcon, UserIcon } from '../components/icons'

export default function Settings() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [toast, setToast] = useState(null)
  const [busy, setBusy] = useState(false)
  const [theme, setTheme] = useState(getTheme())

  const showToast = (msg, isErr = false) => {
    setToast({ msg, isErr })
    setTimeout(() => setToast(null), 3000)
  }

  const load = useCallback(() => {
    settingsApi.get()
      .then(r => {
        setData(r.data)
        if (r.data?.prefs?.theme && THEMES[r.data.prefs.theme]) setTheme(r.data.prefs.theme)
      })
      .catch(e => setError(e.response?.data?.detail || 'Sozlamalar yuklanmadi'))
  }, [])

  useEffect(() => { load() }, [load])

  const update = async (payload, optimistic) => {
    if (busy) return
    setBusy(true)
    if (optimistic) optimistic()
    try {
      await settingsApi.update(payload)
      showToast('✅ Saqlandi')
      load()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Saqlanmadi', true)
      load()
    } finally { setBusy(false) }
  }

  const pickTheme = (id) => {
    setTheme(applyTheme(id))
    update({ theme: id })
  }

  const toggleSnow = () => {
    window.dispatchEvent(new CustomEvent('vento:snow-set', { detail: !(data?.prefs?.snow !== '0') }))
    update({ snow: data?.prefs?.snow === '0' ? 1 : 0 })
  }

  if (error) {
    return (
      <div className="page">
        <PageHeader icon="⚙️" title="Sozlamalar" subtitle="Vento bot sozlamalari" showBalance={false} />
        <div className="glass" style={{ padding: 20, textAlign: 'center' }}>
          <div style={{ fontSize: 28, marginBottom: 8 }}>⚠️</div>
          <div style={{ marginBottom: 12 }}>{error}</div>
          <button className="btn btn-primary" style={{ width: 'auto', padding: '10px 22px' }} onClick={load}>🔄 Qayta urinish</button>
        </div>
      </div>
    )
  }

  if (!data) {
    return <div className="page"><div className="loading-screen" style={{ height: '50vh' }}><div className="spinner" /></div></div>
  }

  const acc = data.account || {}
  const vg = data.ventoguard || {}
  const sec = data.auto_secretary || {}

  return (
    <div className="page">
      <PageHeader icon="⚙️" title="Sozlamalar" subtitle="Vento ekotizimi — real bot sozlamalari" showBalance={false} />

      {/* ===== Account status ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 12 }}>
          <UserIcon size={20} />
          <span style={{ fontWeight: 700, fontSize: 14 }}>Akkaunt holati</span>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 10 }}>
          <div className="stat-pill">
            <span className="sp-val" style={{ color: acc.has_session ? '#6ee7b7' : '#fca5a5' }}>
              {acc.has_session ? '✅ Faol' : '❌ Yo\'q'}
            </span>
            <span className="sp-lbl">Userbot sessiya</span>
          </div>
          <div className="stat-pill">
            <span className="sp-val" style={{ color: '#7dd3fc' }}>{acc.days_left ?? 0}</span>
            <span className="sp-lbl">Obuna (kun)</span>
          </div>
          <div className="stat-pill">
            <span className="sp-val" style={{ color: acc.is_free ? '#fde68a' : 'var(--text-muted)' }}>{acc.is_free ? 'Ha' : 'Yo\'q'}</span>
            <span className="sp-lbl">Bepul rejim</span>
          </div>
          <div className="stat-pill">
            <span className="sp-val" style={{ color: acc.is_admin ? '#c4b5fd' : 'var(--text-muted)' }}>{acc.is_admin ? 'Ha' : 'Yo\'q'}</span>
            <span className="sp-lbl">Admin</span>
          </div>
        </div>
        {!acc.has_session && (
          <div style={{ marginTop: 10, fontSize: 12, color: '#fca5a5', display: 'flex', alignItems: 'center', gap: 6 }}>
            <LinkIcon size={13} /> Sessiya ulash uchun botdagi "📱 Akkaunt ulash" tugmasini bosing
          </div>
        )}
      </div>

      {/* ===== Notifications & Bot features ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
          <CalendarIcon size={20} />
          <span style={{ fontWeight: 700, fontSize: 14 }}>Bildirishnomalar</span>
        </div>
        <div className="priv-row">
          <div>
            <div className="priv-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}><CalendarIcon size={14} /> Bayram & tug'ilgan kun</div>
            <div className="priv-sub">Bayram oldidan eslatma xabarlari (bot orqali)</div>
          </div>
          <button
            className={`switch ${data.notify_holidays ? 'on' : ''}`}
            disabled={busy}
            onClick={() => update({ notify_holidays: data.notify_holidays ? 0 : 1 })}
          />
        </div>
        <div className="priv-row">
          <div>
            <div className="priv-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>🤖 Avto-kotib</div>
            <div className="priv-sub">PM xabarlarga avtomatik javob (userbot)</div>
          </div>
          <button
            className={`switch ${sec.is_enabled ? 'on' : ''}`}
            disabled={busy}
            onClick={() => update({ auto_secretary_enabled: sec.is_enabled ? 0 : 1 })}
          />
        </div>
      </div>

      {/* ===== VentoGuard ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
          <ShieldIcon size={20} />
          <span style={{ fontWeight: 700, fontSize: 14 }}>🛡 VentoGuard</span>
          {vg.available && <span style={{ marginLeft: 'auto', fontSize: 11, color: '#6ee7b7' }}>🟢 Faol</span>}
        </div>
        {vg.available ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 8 }}>
            <div className="stat-pill"><span className="sp-val">{vg.caught_count ?? 0}</span><span className="sp-lbl">Ushlangan</span></div>
            <div className="stat-pill"><span className="sp-val">{vg.deleted_count ?? 0}</span><span className="sp-lbl">O'chirilgan</span></div>
            <div className="stat-pill"><span className="sp-val">{vg.restored_count ?? 0}</span><span className="sp-lbl">Tiklangan</span></div>
          </div>
        ) : (
          <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>VentoGuard statistikasi hozircha mavjud emas</div>
        )}
        <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 10 }}>
          ℹ️ VentoGuard himoyasi userbot sessiyasi orqali doimiy faol — xavfli fayllar karantinaga olinadi.
        </div>
      </div>

      {/* ===== Appearance ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 12, display: 'flex', alignItems: 'center', gap: 6 }}>
          🎨 Ko'rinish
        </div>
        <div className="theme-grid">
          {THEME_ORDER.map(id => {
            const t = THEMES[id]
            const active = theme === id
            return (
              <button key={id} className={`theme-tile ${active ? 'active' : ''}`} onClick={() => pickTheme(id)}>
                <div className="tt-preview" style={{ background: t.preview }} />
                <div className="tt-name">{t.name}</div>
                <div className="tt-check"><CheckIcon size={10} /></div>
              </button>
            )
          })}
        </div>
        <div className="priv-row" style={{ marginTop: 12 }}>
          <div>
            <div className="priv-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}><SnowIcon size={14} /> Qor effekti</div>
            <div className="priv-sub">Ekranda qor animatsiyasi</div>
          </div>
          <button
            className={`switch ${(data.prefs?.snow ?? '1') !== '0' ? 'on' : ''}`}
            disabled={busy}
            onClick={toggleSnow}
          />
        </div>
        <div className="priv-row">
          <div>
            <div className="priv-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}>✨ Animatsiyalar</div>
            <div className="priv-sub">UI animatsiyalari (kelajakda)</div>
          </div>
          <button
            className={`switch ${(data.prefs?.animations ?? '1') !== '0' ? 'on' : ''}`}
            disabled={busy}
            onClick={() => update({ animations: data.prefs?.animations === '0' ? 1 : 0 })}
          />
        </div>
      </div>

      {toast && (
        <div className="toast-wrapper">
          <div className={`toast ${toast.isErr ? 'error' : ''}`}>{toast.msg}</div>
        </div>
      )}
    </div>
  )
}
