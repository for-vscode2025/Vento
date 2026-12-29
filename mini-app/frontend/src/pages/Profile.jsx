import { useState, useEffect } from 'react'
import { useRemaining } from '../utils/subscription'
import { loginApi } from '../api'
import PageHeader from '../components/PageHeader'
import AppleEmoji from '../components/AppleEmoji'
import { THEMES, THEME_ORDER, getTheme, applyTheme } from '../themes'
import { CheckIcon, LinkIcon, CloseIcon, UserIcon, CalendarIcon, WrenchIcon, CrownIcon } from '../components/icons'

export default function Profile({ user, onStartLogin }) {
  const tg = window.Telegram?.WebApp
  const remaining = useRemaining(user?.subscription_expiry, user?.is_free)
  const [sessionStatus, setSessionStatus] = useState(null)
  const [loadingSession, setLoadingSession] = useState(true)
  const [theme, setTheme] = useState(getTheme())
  const [copied, setCopied] = useState(false)
  // Prefer live /api/login/status; fall back to /api/users/me has_session
  // (real verify_session_alive check) so the card never contradicts Dashboard.
  const effectiveHasSession = sessionStatus?.has_session ?? user?.has_session ?? null

  const name = [user?.first_name, user?.last_name].filter(Boolean).join(' ')
  const username = user?.username ? `@${user.username}` : '—'

  useEffect(() => {
    loginApi.status()
      .then(r => setSessionStatus(r.data))
      .catch(() => setSessionStatus(null))
      .finally(() => setLoadingSession(false))
    const onTheme = (e) => setTheme(e.detail)
    window.addEventListener('vento:theme', onTheme)
    return () => window.removeEventListener('vento:theme', onTheme)
  }, [])

  const pickTheme = (id) => setTheme(applyTheme(id))

  const copyReferral = async () => {
    const link = user?.referral_link
    if (!link) return
    try {
      await navigator.clipboard.writeText(link)
    } catch {
      const ta = document.createElement('textarea')
      ta.value = link
      document.body.appendChild(ta)
      ta.select()
      document.execCommand('copy')
      ta.remove()
    }
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
    tg?.showAlert?.('📋 Havola nusxalandi! Do\'stlaringizga yuboring.')
  }

  const handleLogout = () => {
    if (tg) {
      tg.showConfirm(
        '🔓 Sessiyani uzmoqchimisiz?\n\nUzilgandan so\'ng bot funksiyalari ishlashni to\'xtatadi.',
        async (confirmed) => {
          if (confirmed) {
            await loginApi.logout().catch(() => {})
            setSessionStatus({ has_session: false, step: 'idle' })
          }
        }
      )
    } else {
      loginApi.logout().then(() => {
        setSessionStatus({ has_session: false, step: 'idle' })
      })
    }
  }

  return (
    <div className="page">
      <PageHeader icon="👤" title="Profil" subtitle={name || username} />

      <div className="card glass snow-target" style={{ textAlign: 'center', padding: '28px 20px' }}>
        {user?.photo_url
          ? <img src={user.photo_url} alt="avatar" style={{ width: 84, height: 84, borderRadius: '50%', marginBottom: 12, objectFit: 'cover', boxShadow: '0 0 0 3px rgba(192,132,252,0.55), 0 0 24px rgba(192,132,252,0.45)' }} />
          : <div style={{ width: 84, height: 84, borderRadius: '50%', background: 'linear-gradient(135deg,var(--accent),var(--accent-2))', display: 'flex', alignItems: 'center', justifyContent: 'center', margin: '0 auto 12px', boxShadow: '0 0 0 3px rgba(192,132,252,0.55), 0 0 24px rgba(192,132,252,0.45)' }}><UserIcon size={40} /></div>
        }
        <h2 style={{ fontSize: 20, fontWeight: 700 }}>{name || 'Foydalanuvchi'}</h2>
        <p style={{ color: 'var(--text-muted)', fontSize: 14, marginTop: 4 }}>{username}</p>
        <div style={{ marginTop: 12, display: 'flex', gap: 8, justifyContent: 'center', flexWrap: 'wrap' }}>
          {user?.is_admin ? (
            <span className="badge badge-purple"><CrownIcon size={13} /> VIP Obuna</span>
          ) : remaining.active ? (
            <span className="badge badge-success"><CheckIcon size={13} /> Obuna faol</span>
          ) : (
            <span className="badge badge-danger"><AppleEmoji emoji="❌" size={12} /> Obuna yo'q</span>
          )}
        </div>
        {remaining.active && !remaining.free && (
          <p className="countdown" style={{ marginTop: 10, fontSize: 18 }}>{remaining.label}</p>
        )}
      </div>

      <div className="card glass-sm snow-target">
        <div className="list-item">
          <div className="item-left">
            <div className="item-icon"><AppleEmoji emoji="🆔" size={20} /></div>
            <div>
              <div className="item-title">Telegram ID</div>
              <div className="item-sub">Sizning noyob identifikatoringiz</div>
            </div>
          </div>
          <div className="item-value" style={{ fontFamily: 'monospace' }}>{user?.id}</div>
        </div>

        <div className="list-item">
          <div className="item-left">
            <div className="item-icon"><AppleEmoji emoji="🌐" size={20} /></div>
            <div>
              <div className="item-title">Til</div>
            </div>
          </div>
          <div className="item-value">{user?.language_code?.toUpperCase() || 'UZ'}</div>
        </div>

        <div className="list-item">
          <div className="item-left">
            <div className="item-icon"><CalendarIcon size={20} /></div>
            <div>
              <div className="item-title">Obuna tugash sanasi</div>
            </div>
          </div>
          <div className="item-value">
            {user?.is_admin
              ? 'Cheksiz (VIP)'
              : user?.is_free
                ? 'Cheksiz'
                : user?.subscription_expires_at > 0
                  ? `${new Date(user.subscription_expires_at * 1000).toLocaleDateString('uz-UZ')} (${user.subscription_days_left ?? 0} kun qoldi)`
                  : '—'
            }
          </div>
        </div>

        {user?.is_admin && (
          <div className="list-item">
            <div className="item-left">
              <div className="item-icon"><WrenchIcon size={20} /></div>
              <div>
                <div className="item-title">Admin huquqlari</div>
              </div>
            </div>
            <span className="badge badge-purple">Faol</span>
          </div>
        )}
      </div>

      {/* ===== Referral card ===== */}
      <div className="card glass snow-target" style={{ marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 10 }}>
          <div className="earn-ico" style={{ width: 42, height: 42 }}><AppleEmoji emoji="👥" size={24} /></div>
          <div style={{ flex: 1 }}>
            <div style={{ fontWeight: 800, fontSize: 15 }}>Takliflar (Referal)</div>
            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>
              Jami taklif qilingan: <b style={{ color: 'var(--text)' }}>{user?.referral_count ?? 0}</b> ta
            </div>
          </div>
        </div>
        <div className="priv-sub" style={{ fontSize: 12, marginBottom: 12 }}>
          🎁 Har bir yangi do'st uchun <b>+3 VenCoin</b>, ular akkaunt ulaganda yana <b>+5 VenCoin</b> bonus!
        </div>
        {user?.referral_link && (
          <button className="btn btn-primary snow-target" onClick={copyReferral} style={{ width: '100%' }}>
            {copied ? '✅ Nusxalandi!' : '📋 Havolani nusxalash'}
          </button>
        )}
      </div>

      <p className="section-title">Telegram Sessiya</p>
      <div className="card glass-sm snow-target" style={{ marginBottom: 16 }}>
        {loadingSession ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
            <div className="spinner" style={{ width: 20, height: 20, borderWidth: 2 }} />
            <span style={{ fontSize: 13, color: 'var(--text-muted)' }}>Tekshirilmoqda...</span>
          </div>
        ) : effectiveHasSession ? (
          <div>
            <div className="list-item" style={{ paddingTop: 0 }}>
              <div className="item-left">
                <div className="item-icon"><CheckIcon size={20} /></div>
                <div>
                  <div className="item-title">Sessiya faol</div>
                  <div className="item-sub">Bot funksiyalari faol ishlayapti</div>
                </div>
              </div>
              <span className="badge badge-success">Faol</span>
            </div>
            <button
              className="btn btn-danger"
              onClick={handleLogout}
              id="profile-logout-btn"
              style={{ marginTop: 12, width: '100%' }}
            >
              <CloseIcon size={15} /> Sessiyani Uzish
            </button>
          </div>
        ) : (
          <div>
            <div className="list-item" style={{ paddingTop: 0 }}>
              <div className="item-left">
                <div className="item-icon"><AppleEmoji emoji="⚠️" size={20} /></div>
                <div>
                  <div className="item-title">Sessiya yo'q</div>
                  <div className="item-sub">Bot funksiyalari ishlamasligi mumkin</div>
                </div>
              </div>
              <span className="badge badge-warning">Ulanmagan</span>
            </div>
            <button
              className="btn btn-primary"
              onClick={onStartLogin}
              id="profile-connect-btn"
              style={{ marginTop: 12 }}
            >
              <LinkIcon size={16} /> Sessiya Ulash
            </button>
          </div>
        )}
      </div>

      {/* ===== Theme switcher ===== */}
      <p className="section-title">Ko'rinish Mavzusi</p>
      <div className="glass snow-target" style={{ padding: 14, marginBottom: 16 }}>
        <div className="theme-grid">
          {THEME_ORDER.map(id => {
            const t = THEMES[id]
            const active = theme === id
            return (
              <button
                key={id}
                className={`theme-tile ${active ? 'active' : ''}`}
                onClick={() => pickTheme(id)}
              >
                <div className="tt-preview" style={{ background: t.preview }} />
                <div className="tt-name">{t.name}</div>
                <div className="tt-check">✓</div>
              </button>
            )
          })}
        </div>
      </div>

      <button
        className="btn btn-ghost"
        onClick={() => tg?.close()}
        style={{ marginTop: 4 }}
        id="profile-close-btn"
      >
        <CloseIcon size={15} /> Yopish
      </button>
    </div>
  )
}
