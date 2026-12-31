import { useState, useEffect, useCallback } from 'react'
import { dashboardApi, checkinApi, promoApi, questsApi, subscriptionApi } from '../api'
import PageHeader from '../components/PageHeader'
import AppleEmoji, { RichEmoji } from '../components/AppleEmoji'
import { CoinIcon, FreezeIcon, CheckIcon } from '../components/icons'

function confetti() {
  const colors = ['#34d399', '#22d3ee', '#a78bfa', '#fbbf24', '#f472b6', '#fff']
  for (let i = 0; i < 30; i++) {
    const el = document.createElement('div')
    el.className = 'confetti-piece'
    el.style.left = Math.random() * 100 + 'vw'
    el.style.top = '-10px'
    el.style.background = colors[i % colors.length]
    el.style.animationDelay = Math.random() * 0.4 + 's'
    el.style.width = el.style.height = (5 + Math.random() * 6) + 'px'
    document.body.appendChild(el)
    setTimeout(() => el.remove(), 1600)
  }
}

const EARN = [
  ['🎁', 'Kunlik bonus', 'Har kuni +1..+3 (7 kunlik tsikl)'],
  ['🎂', "Tug'ilgan kun", "Bir martalik +5"],
  ['👑', "Obuna sovg'asi", 'Obuna beruvchilarga'],
  ['🏦', 'Transfer', "Do'stingizdan qabul qiling (1 komissiya)"],
]

export default function Shop() {
  const [dash, setDash] = useState(null)
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useState(null)
  const [promoCode, setPromoCode] = useState('')
  const [quests, setQuests] = useState([])
  const [questBusy, setQuestBusy] = useState(null)
  const [vcBundles, setVcBundles] = useState([])
  const [vcBusy, setVcBusy] = useState(null)

  const load = useCallback(() => {
    dashboardApi.get().then(r => setDash(r.data)).catch(() => {})
    questsApi.list().then(r => setQuests(r.data.quests || [])).catch(() => {})
    subscriptionApi.getPlans().then(r => setVcBundles(r.data.vc_bundles || [])).catch(() => {})
  }, [])

  useEffect(() => { load() }, [load])

  const showToast = (m, err = false) => {
    setToast({ m, err })
    setTimeout(() => setToast(null), 3000)
  }

  const buyFreeze = async () => {
    if (busy) return
    setBusy(true)
    try {
      const r = await checkinApi.buyFreeze()
      showToast(`Muzlatgich olindi! (${r.data.streak_freezes}/${dash?.freeze_max})`)
      load()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const redeemPromo = async () => {
    const code = promoCode.trim()
    if (!code || busy) return
    setBusy(true)
    try {
      const r = await promoApi.redeem(code)
      confetti()
      showToast(`🎉 Promokod! +${r.data.reward} 🪙`)
      setPromoCode('')
      load()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const claimQuest = async (q) => {
    if (questBusy) return
    setQuestBusy(q.id)
    try {
      const r = await questsApi.claim(q.id)
      confetti()
      showToast(`🎯 ${q.title} — +${r.data.reward} 🪙`)
      load()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
      questsApi.list().then(r => setQuests(r.data.quests || [])).catch(() => {})
    } finally { setQuestBusy(null) }
  }

  const buyVcPack = (key) => {
    const tg = window.Telegram?.WebApp
    if (!tg) { showToast('Stars to\'lovi faqat Telegram ichida ishlaydi', true); return }
    setVcBusy(key)
    subscriptionApi.createInvoiceFor('vc', key)
      .then(res => {
        tg.openInvoice(res.data.invoice_link, (status) => {
          setVcBusy(null)
          if (status === 'paid' || status === 'completed') {
            tg.showAlert('✅ To\'lov muvaffaqiyatli!', () => load())
          }
        })
      })
      .catch(e => { setVcBusy(null); showToast(e.response?.data?.detail || 'Xatolik', true) })
  }

  const freezeMax = dash?.freeze_max ?? 3
  const freezes = dash?.streak_freezes ?? 0

  return (
    <div className="page" style={{ paddingBottom: '7rem' }}>
      <PageHeader icon="🛍" title="Do'kon" subtitle="VenCoin bilan foydali buyumlar" />

      <div className="winter-hero glass snow-target" style={{ padding: 18, marginBottom: 16, borderRadius: 20 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
          <div>
            <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>Sizning balansingiz</div>
            <div className="vc-pill" style={{ marginTop: 6, fontSize: 20 }}>
              <CoinIcon size={20} /> {dash?.vencoin ?? '—'}
            </div>
          </div>
          <CoinIcon size={44} />
        </div>
      </div>

      {/* ===== 3D Streak Freeze card ===== */}
      <div className="gift3d-scene" style={{ marginBottom: 16 }}>
        <div className="gift3d snow-target" style={{ padding: '20px 16px' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12 }}>
            <div className="earn-ico" style={{ width: 46, height: 46, flexShrink: 0 }}><FreezeIcon size={26} /></div>
            <div style={{ flex: 1, minWidth: 0, textAlign: 'left' }}>
              <div style={{ fontWeight: 800, fontSize: 16 }}>Streak Muzlatgichi</div>
              <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 2 }}>
                1 kunlik uzilishni qoplaydi · {dash?.freeze_price ?? 15} <CoinIcon size={11} />
              </div>
            </div>
            <button
              className="btn btn-primary snow-target"
              style={{ width: 'auto', padding: '10px 16px', fontSize: 13, flexShrink: 0, whiteSpace: 'nowrap' }}
              disabled={busy || (dash && !dash.is_admin && freezes >= freezeMax)}
              onClick={buyFreeze}
            >
              Sotib olish
            </button>
          </div>
          {/* crystal slots */}
          <div style={{ display: 'flex', gap: 8, marginTop: 14, justifyContent: 'center' }}>
            {Array.from({ length: freezeMax }).map((_, i) => (
              <div
                key={i}
                style={{
                  width: 26, height: 34, borderRadius: 8,
                  background: i < freezes
                    ? 'linear-gradient(170deg, rgba(186,230,253,0.85), rgba(56,189,248,0.55))'
                    : 'rgba(255,255,255,0.06)',
                  border: `1px solid ${i < freezes ? 'rgba(186,230,253,0.7)' : 'rgba(255,255,255,0.14)'}`,
                  boxShadow: i < freezes ? '0 0 12px rgba(125,211,252,0.5), inset 0 1px 0 rgba(255,255,255,0.6)' : 'inset 0 1px 0 rgba(255,255,255,0.12)',
                }}
              />
            ))}
            <span style={{ fontSize: 12, color: 'var(--text-muted)', alignSelf: 'center', marginLeft: 6 }}>{freezes}/{freezeMax}</span>
          </div>
        </div>
      </div>

      {/* ===== Earn methods ===== */}
      <div className="glass snow-target" style={{ padding: 16 }}>
        <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 6 }}>VenCoin olish usullari</div>
        {EARN.map(([emoji, t, d]) => (
          <div key={t} className="earn-row">
            <div className="earn-ico"><AppleEmoji emoji={emoji} size={22} /></div>
            <div style={{ flex: 1 }}>
              <div className="priv-label" style={{ fontSize: 13 }}>{t}</div>
              <div className="priv-sub">{d}</div>
            </div>
          </div>
        ))}
      </div>

      {/* ===== VenCoin Stars packs ===== */}
      {vcBundles.length > 0 && (
        <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
          <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 10, display: 'flex', alignItems: 'center', gap: 6 }}>
            <AppleEmoji emoji="💎" size={20} /> VenCoin — Stars bilan sotib olish
          </div>
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
            {vcBundles.map(b => (
              <button
                key={b.key}
                className="btn btn-primary snow-target"
                style={{ width: '100%', padding: '10px 8px', fontSize: 12 }}
                disabled={vcBusy !== null}
                onClick={() => buyVcPack(b.key)}
              >
                {vcBusy === b.key ? '...' : `${b.label} · ${b.stars}⭐`}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* ===== Promo & Quests ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 10, display: 'flex', alignItems: 'center', gap: 6 }}>
          <AppleEmoji emoji="🎟" size={20} /> Promokod
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          <input
            className="input"
            placeholder="Promokodni kiriting"
            value={promoCode}
            onChange={e => setPromoCode(e.target.value.toUpperCase())}
            maxLength={32}
            style={{ flex: 1 }}
          />
          <button
            className="btn btn-primary snow-target"
            style={{ width: 'auto', padding: '10px 16px', fontSize: 13, flexShrink: 0 }}
            disabled={busy || !promoCode.trim()}
            onClick={redeemPromo}
          >
            Qo'llash
          </button>
        </div>
      </div>

      {quests.length > 0 && (
        <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
          <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 10, display: 'flex', alignItems: 'center', gap: 6 }}>
            <AppleEmoji emoji="🎯" size={20} /> Kunlik vazifalar
          </div>
          {quests.map(q => {
            const questEmoji = q.quest_type === 'channel' ? '📢' : q.quest_type === 'gift' ? '🎁' : '⚡'
            const canClaim = !q.completed && q.eligible
            return (
              <div key={q.id} className="earn-row" style={{ alignItems: 'flex-start' }}>
                <div className="earn-ico"><AppleEmoji emoji={questEmoji} size={20} /></div>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div className="priv-label" style={{ fontSize: 13 }}>{q.title}</div>
                  <div className="priv-sub">
                    {q.quest_type === 'channel' ? `Kanal: ${q.target_value}` :
                     q.quest_type === 'gift' ? `${q.target_value || 1} ta sovg'a yuborish` :
                     `${q.target_value || 1} ta utag`}
                    {q.completed ? ' · ✅ bajarildi' : q.eligible ? ' · ✅ tayyor' : ''}
                  </div>
                </div>
                <div style={{ textAlign: 'right', flexShrink: 0 }}>
                  <div style={{ fontSize: 12, fontWeight: 700, color: '#fde68a' }}>+{q.reward} <CoinIcon size={10} /></div>
                  <button
                    className={`btn snow-target ${canClaim ? 'btn-primary' : ''}`}
                    style={{ width: 'auto', padding: '5px 12px', fontSize: 11, marginTop: 4, opacity: q.completed ? 0.5 : 1 }}
                    disabled={q.completed || !q.eligible || questBusy === q.id}
                    onClick={() => claimQuest(q)}
                  >
                    {q.completed ? <CheckIcon size={12} /> : 'Olish'}
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {toast && (
        <div className="toast-wrapper">
          <div className={`toast ${toast.err ? 'error' : ''}`}><RichEmoji text={toast.m} size={14} /></div>
        </div>
      )}
    </div>
  )
}
