import { useEffect, useState } from 'react'
import { subscriptionApi } from '../api'
import { useRemaining } from '../utils/subscription'

export default function Subscription({ user }) {
  const [data, setData] = useState(null)
  const [plans, setPlans] = useState(null)
  const [loading, setLoading] = useState(true)
  const [paying, setPaying] = useState(null)

  useEffect(() => {
    subscriptionApi.get()
      .then(r => setData(r.data))
      .finally(() => setLoading(false))
    subscriptionApi.getPlans()
      .then(r => setPlans(r.data))
      .catch(() => {})
  }, [])

  const expiry = data?.subscription_expires_at ?? data?.expiry_date ?? user?.subscription_expires_at ?? user?.subscription_expiry ?? 0
  const isFree = data?.is_free ?? user?.is_free
  const isAdmin = !!(data?.is_admin ?? user?.is_admin)
  const remaining = useRemaining(expiry, isFree || isAdmin)
  const daysLeft = data?.subscription_days_left ?? user?.subscription_days_left
  const subStatus = data?.subscription_status ?? user?.subscription_status
  const canPurchase = !loading && !isFree && !isAdmin && !remaining.active

  const openInvoice = (type, key) => {
    const tg = window.Telegram?.WebApp
    if (!tg) {
      alert("Telegram WebApp topilmadi. Stars to'lovi faqat Telegram messenjeri ichida ishlaydi.")
      return
    }

    setPaying(`${type}_${key}`)
    subscriptionApi.createInvoiceFor(type, key)
      .then(res => {
        const link = res.data.invoice_link
        tg.openInvoice(link, (status) => {
          setPaying(null)
          if (status === 'paid' || status === 'completed') {
            tg.showAlert("Tabriklaymiz! To'lov muvaffaqiyatli amalga oshirildi.", () => {
              window.location.reload()
            })
          } else {
            tg.showAlert(`To'lov holati: ${status}`)
          }
        })
      })
      .catch(err => {
        setPaying(null)
        const errMsg = err.response?.data?.detail || err.message || "Xatolik yuz berdi"
        tg.showAlert(`To'lov oynasini ochib bo'lmadi:\n${errMsg}`)
      })
  }

  const expiryDate = expiry
    ? new Date(expiry * 1000).toLocaleString('uz-UZ', {
        day: '2-digit', month: '2-digit', year: 'numeric',
        hour: '2-digit', minute: '2-digit',
      })
    : null

  const progressPct = remaining.active && !remaining.free
    ? Math.min(100, (remaining.ms / (30 * 86400 * 1000)) * 100)
    : 0

  return (
    <div className="page">
      <div className="page-header">
        <h1>⭐ Obuna</h1>
      </div>

      <div className="hero-card">
        <div style={{ fontSize: 40, marginBottom: 12 }}>
          {isAdmin ? '👑' : remaining.active ? '✅' : '❌'}
        </div>
        {isAdmin && (
          <span className="badge badge-purple" style={{
            fontSize: 13, padding: '6px 14px', marginBottom: 10,
            background: 'linear-gradient(135deg, rgba(192,132,252,0.25), rgba(147,51,234,0.25))',
            border: '1px solid rgba(192,132,252,0.5)', color: '#e9d5ff',
          }}>👑 VIP Obuna</span>
        )}
        <h2 style={{ fontSize: 20 }}>
          {isAdmin
            ? 'VIP Obuna'
            : remaining.free
              ? 'Bepul (cheksiz)'
              : remaining.active
                ? remaining.label
                : 'Obuna faol emas'
          }
        </h2>
        {isAdmin && (
          <p className="sub-text">Obuna tugash sanasi: Cheksiz (VIP)</p>
        )}
        {remaining.active && !remaining.free && !isAdmin && (
          <p className="sub-text">Teskari sanoq — tasdiqlangan / uzaytirilgan muddat</p>
        )}
        {expiryDate && remaining.active && !remaining.free && !isAdmin && (
          <p className="sub-text">
            Tugash: {expiryDate}
            {typeof daysLeft === 'number' ? ` (${daysLeft} kun qoldi)` : ''}
          </p>
        )}
        {subStatus === 'expired' && (
          <p className="sub-text" style={{ color: 'var(--danger)' }}>❌ Obuna faol emas</p>
        )}
        {remaining.active && !remaining.free && (
          <div className="sub-progress">
            <div className="sub-progress-bar" style={{ width: `${progressPct}%` }} />
          </div>
        )}
      </div>

      {canPurchase && plans?.plans?.length > 0 && (
        <>
          <p className="section-title">Tariflarni tanlang</p>
          {plans.plans.map(p => {
            const isCurrent = plans.plan_tier === p.key
            return (
              <div key={p.key} className="card card-gradient" style={{ marginBottom: 12 }}>
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                    <div style={{ fontSize: 30 }}>{p.key === 'ultra' ? '💎' : p.key === 'max' ? '🔥' : p.key === 'pro' ? '⚡' : '⭐'}</div>
                    <div>
                      <div style={{ fontWeight: 800, fontSize: 17 }}>{p.name}</div>
                      <div style={{ color: 'var(--text-muted)', fontSize: 12 }}>{p.days_label}</div>
                    </div>
                  </div>
                  {p.mult > 1 && <span className="badge badge-purple">🔥 {p.mult}x</span>}
                </div>
                <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 12 }}>
                  +{p.vc_bonus} VenCoin bonus · Streak {p.mult}x
                </div>
                <button
                  className="btn btn-primary"
                  disabled={paying !== null || !plans.can_buy}
                  onClick={() => openInvoice('plan', p.key)}
                >
                  {paying === `plan_${p.key}` ? 'Yuklanmoqda...' : `⭐ ${p.stars} Stars — ${p.name}`}
                </button>
              </div>
            )
          })}
          <button className="btn" style={{ marginBottom: 16, opacity: 0.7 }} disabled>
            💳 Karta orqali (Tez kunda)
          </button>
        </>
      )}

      {plans?.vc_bundles?.length > 0 && (
        <>
          <p className="section-title">🪙 VenCoin to'plamlari</p>
          <div className="card">
            {plans.vc_bundles.map(b => (
              <div key={b.label} className="list-item">
                <div className="item-left">
                  <div className="item-icon">🪙</div>
                  <div>
                    <div className="item-title">{b.label}</div>
                    <div className="item-sub">{b.stars} Telegram Stars</div>
                  </div>
                </div>
                <button
                  className="btn btn-primary"
                  style={{ width: 'auto', padding: '6px 14px', fontSize: 12 }}
                  disabled={paying !== null}
                  onClick={() => openInvoice('vc', b.key)}
                >
                  Sotib olish
                </button>
              </div>
            ))}
          </div>
        </>
      )}

      {data?.payment_history?.length > 0 && (
        <>
          <p className="section-title">To'lovlar tarixi</p>
          <div className="card">
            {data.payment_history.map((p, i) => (
              <div key={i} className="list-item">
                <div className="item-left">
                  <div className="item-icon">💳</div>
                  <div>
                    <div className="item-title">{p.amount} {p.currency}</div>
                    <div className="item-sub">
                      {new Date(p.created_at * 1000).toLocaleDateString('uz-UZ')}
                    </div>
                  </div>
                </div>
                <span className={`badge ${p.status === 'paid' ? 'badge-success' : 'badge-warning'}`}>
                  {p.status === 'paid' ? 'To\'langan' : p.status}
                </span>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
