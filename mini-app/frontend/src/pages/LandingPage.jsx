import React, { useState, useEffect } from 'react'
import { botApi } from '../api'
import AppleEmoji, { RichEmoji } from '../components/AppleEmoji'
import AuroraBackground from '../components/AuroraBackground'
import SnowCanvas from '../components/SnowCanvas'
import { THEMES, THEME_ORDER, getTheme, applyTheme } from '../themes'

const GUIDES = {
  utag: {
    icon: '🏷',
    title: 'Aqlli Utag & Guruh vositalari',
    intro: 'Guruh a\'zolarini toza, tartibli va xavfsiz tarzda chaqirish uchun:',
    steps: [
      'Botga kiring va guruhingizda admin qiling — Utag faqat adminlar uchun ishlaydi.',
      'Chaqirish uchun buyruqni yuboring: a\'zolar ro\'yxati beriladi, ustiga yozing yoki tanlang.',
      'Taymerlarni sozlang: har X daqiqada avtomatik chaqiruv yoki xabar.',
      'Chaqiruv matnini o\'zingizcha sozlang — maxsus salomlashuv va formatlar qo\'shing.',
    ],
  },
  audience: {
    icon: '🔍',
    title: 'Auditoriya & Xabarlar',
    intro: 'Ochiq guruhlardan faol a\'zolarni topish va xabar yuborish:',
    steps: [
      'Bazalarni oching — ochiq guruhlar bo\'yicha a\'zolar ro\'yxati yig\'iladi.',
      'Kerakli guruh yoki filtr bo\'yicha auditoriyani tanlang.',
      'Xabar matnini yozing va rejalashtirilgan vaqtni belgilang.',
      'Yuborish xavfsiz rejimda kechadi — to\'xtatish tugmasi har doim mavjud.',
    ],
  },
  vencoin: {
    icon: '🪙',
    title: 'VenCoin & 3D Sovg\'alar',
    intro: 'Kunlik bonuslar va do\'stlaringizga sovg\'a yuborish:',
    steps: [
      'Har kuni kiring — ketma-ketlik bonusingiz oshadi: +1 / +2 / +3 VenCoin.',
      'Promokod va kunlik vazifalarni bajaring — qo\'shimcha VenCoin oling.',
      'Sovg\'a katalogidan Rose, Cake, Diamond yoki Crown tanlang.',
      'Do\'stingiz ID\'si va xabar yozib yuboring — sovg\'a 3D ko\'rinishda yetib boradi.',
    ],
  },
  alarm: {
    icon: '⏰',
    title: 'Aqlli Budilnik & Ob-havo',
    intro: 'Tongda uyg\'onish va ob-havo prognozi bir joyda:',
    steps: [
      'Budilnikda soat va takrorlanish (har kuni/haftada/bir marta) tanlang.',
      'Vaqt yetganda Telegram qo\'ng\'irog\'ingiz chaqiradi — ovozli salom + tugmalar.',
      'Snooze (+5 daqiqa) yoki-dismiss tugmalarini bosing.',
      'Ob-havo: shahringizni tanlang — bugun va keyingi 2 kun prognozi, 07:30 da eslatma.',
    ],
  },
  holidays: {
    icon: '🎉',
    title: 'Bayramlar & Vazifalar',
    intro: 'Tug\'ilgan kun va bayramlarni hech qachon unutmang:',
    steps: [
      'Profilingizga tug\'ilgan kun sanangizni kiriting — +5 VenCoin bonus.',
      'Do\'stlaringizning tug\'ilgan kunida avtomatik tabrik xabari yuboriladi.',
      'O\'zbekiston bayramlari kunida maxsus tabriklar ko\'rsatiladi.',
      'Kunlik vazifalarni bajaring — har biri bonus VenCoin beradi.',
    ],
  },
}

const PLANS = [
  { name: 'Plus', days: 30, stars: 100, bonus: null },
  { name: 'Pro', days: 90, stars: 250, bonus: '2x bonus' },
  { name: 'Max', days: 180, stars: 500, bonus: '3x bonus' },
  { name: 'Ultra', days: 365, stars: 900, bonus: '5x bonus' },
]

export default function LandingPage() {
  const [botUsername, setBotUsername] = useState(
    () => import.meta.env.VITE_BOT_USERNAME || ''
  )
  const [snowOn, setSnowOn] = useState(true)
  const [theme, setTheme] = useState(getTheme())
  const [guide, setGuide] = useState(null)
  const tg = window.Telegram?.WebApp

  useEffect(() => {
    botApi.info()
      .then(r => {
        const un = r.data?.username
        if (un) setBotUsername(un)
      })
      .catch(() => {})
  }, [])

  useEffect(() => {
    const onState = (e) => setSnowOn(!!e.detail)
    const onTheme = (e) => setTheme(e.detail)
    window.addEventListener('vento:snow-state', onState)
    window.addEventListener('vento:theme', onTheme)
    return () => {
      window.removeEventListener('vento:snow-state', onState)
      window.removeEventListener('vento:theme', onTheme)
    }
  }, [])

  const toggleSnow = () => {
    window.dispatchEvent(new CustomEvent('vento:snow-set', { detail: !snowOn }))
  }
  const pickTheme = (id) => setTheme(applyTheme(id))
  const botLink = `https://t.me/${botUsername || ''}`

  const featureCards = [
    { key: 'utag', icon: '🏷', title: 'Aqlli Utag & Guruh vositalari', text: "Guruh a'zolarini tezkor chaqirish, taymerlar va foydali chat vositalari." },
    { key: 'audience', icon: '🔍', title: 'Auditoriya & Xabarlar', text: "Ochiq guruhlardan auditoriya yig'ish va rejalashtirilgan xabarlar yuborish." },
    { key: 'vencoin', icon: '🪙', title: "VenCoin & 3D Sovg'alar", text: "Kunlik kirish bonuslari, do'stlarga 3D sovg'alar yuborish, Top-7 reyting va promokodlar." },
    { key: 'alarm', icon: '⏰', title: 'Aqlli Budilnik & 🌤 Ob-havo', text: "Ertalabki ovozli uyg'otish qo'ng'iroqlari hamda O'zbekiston shaharlari bo'yicha kunlik ob-havo prognozi." },
    { key: 'holidays', icon: '🎉', title: 'Bayramlar & Vazifalar', text: "Tug'ilgan kun va bayram tabriklari hamda qo'shimcha bonusli kunlik vazifalar." },
  ]

  return (
    <div className="app">
      <AuroraBackground theme={theme} />
      <SnowCanvas enabled={snowOn} />

      {/* ===== floating atmosphere controls ===== */}
      <div className="landing-topbar">
        <button className={`snow-toggle ${snowOn ? 'on' : ''}`} onClick={toggleSnow}>
          <AppleEmoji emoji="❄️" size={14} /> Qor
        </button>
        <div className="landing-theme-row">
          {THEME_ORDER.map(id => {
            const t = THEMES[id]
            const active = theme === id
            return (
              <button
                key={id}
                className={`landing-theme-pill ${active ? 'active' : ''}`}
                onClick={() => pickTheme(id)}
                title={t.name}
              >
                <span className="lt-dot" style={{ background: t.preview }} />
                {t.name}
              </button>
            )
          })}
        </div>
      </div>

      <div className="page" style={{ padding: '130px 16px 50px', maxWidth: '860px', margin: '0 auto', width: '100%', position: 'relative', zIndex: 2 }}>
        {/* ===== Hero ===== */}
        <div className="card glass snow-target" style={{ textAlign: 'center', padding: '36px 24px', marginBottom: 20 }}>
          <div style={{
            width: 84, height: 84,
            background: 'linear-gradient(135deg, #34d399, #22d3ee 55%, #a78bfa)',
            borderRadius: 26,
            display: 'flex', alignItems: 'center', justifyContent: 'center',
            margin: '0 auto 18px', fontSize: 44,
            boxShadow: '0 12px 40px rgba(52,211,153,0.35), inset 0 1px 0 rgba(255,255,255,0.5)',
          }}>
            <AppleEmoji emoji="⚡" size={44} />
          </div>
          <h1 style={{ fontSize: 28, fontWeight: 800, letterSpacing: '-0.5px', marginBottom: 10 }}>
            <RichEmoji text="Vento — Telegram avtomatlashtirish va lifestyle yordamchisi" size={26} />
          </h1>
          <p style={{ color: 'var(--text-muted)', fontSize: 14, lineHeight: 1.55, maxWidth: 560, margin: '0 auto 22px' }}>
            Guruhlar, auditoriya, sovg'alar, ob-havo va kundalik vazifalar —
            barchasi bitta shinam Telegram botida jamlangan.
          </p>
          <a
            href={botLink}
            target={tg ? '_self' : '_blank'}
            rel="noreferrer"
            className="btn btn-primary"
            style={{ textDecoration: 'none', display: 'inline-flex', alignItems: 'center', gap: 8, fontSize: 16, padding: '14px 28px' }}
          >
            ✈️ Telegramda ochish
          </a>
        </div>

        {/* ===== Feature showcase ===== */}
        <p className="section-title">Imkoniyatlar</p>
        <div style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))',
          gap: 14, marginBottom: 24,
        }}>
          {featureCards.map((f) => (
            <button
              key={f.key}
              className="card glass-sm snow-target feature-card-btn"
              onClick={() => setGuide(f.key)}
              style={{ padding: '18px 16px', border: 'none', fontFamily: 'inherit' }}
            >
              <div style={{ fontSize: 26, marginBottom: 8 }}><AppleEmoji emoji={f.icon} size={26} /></div>
              <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 6, color: 'var(--text)' }}>
                <RichEmoji text={f.title} size={13} />
              </div>
              <p style={{ fontSize: 12, color: 'var(--text-muted)', lineHeight: 1.5, margin: 0 }}>
                <RichEmoji text={f.text} size={13} />
              </p>
              <span className="guide-badge">Qanday ishlaydi? →</span>
            </button>
          ))}
        </div>

        {/* ===== Subscription plans ===== */}
        <p className="section-title">Tarif Paketlari</p>
        <div style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
          gap: 14, marginBottom: 24,
        }}>
          {PLANS.map((p) => (
            <div key={p.name} className="card glass snow-target" style={{ padding: '20px 16px', textAlign: 'center' }}>
              <div style={{ fontWeight: 800, fontSize: 17, marginBottom: 4 }}>{p.name}</div>
              <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 10 }}>{p.days} kun</div>
              <div style={{ fontSize: 22, fontWeight: 800, marginBottom: 4 }}>⭐ {p.stars}</div>
              {p.bonus
                ? <div className="badge badge-success" style={{ marginBottom: 12 }}>{p.bonus}</div>
                : <div style={{ height: 26 }} />}
              <a
                href={botLink}
                target={tg ? '_self' : '_blank'}
                rel="noreferrer"
                className="btn btn-primary"
                style={{ textDecoration: 'none', fontSize: 13, padding: '9px 14px', display: 'block' }}
              >
                Tanlash
              </a>
            </div>
          ))}
        </div>

        {/* ===== Footer CTA ===== */}
        <div className="card card-gradient snow-target" style={{ textAlign: 'center', padding: '24px' }}>
          <h3 style={{ fontSize: 16, fontWeight: 700, marginBottom: 6 }}>
            <RichEmoji text="Boshlash uchun tayyormisiz?" size={16} />
          </h3>
          <p style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 16, lineHeight: 1.4 }}>
            Botga kiring, profilingizni ulang va barcha imkoniyatlardan darhol foydalaning.
          </p>
          <a
            href={botLink}
            target={tg ? '_self' : '_blank'}
            rel="noreferrer"
            className="btn btn-primary"
            style={{ textDecoration: 'none' }}
          >
            <RichEmoji text="✈️ Telegramda ochish" size={15} />
          </a>
        </div>
      </div>

      {/* ===== Guide modal ===== */}
      {guide && GUIDES[guide] && (
        <div className="guide-overlay" onClick={() => setGuide(null)}>
          <div className="guide-modal glass" onClick={(e) => e.stopPropagation()}>
            <button className="guide-close" onClick={() => setGuide(null)}>✕</button>
            <div style={{ fontSize: 30, marginBottom: 6 }}><AppleEmoji emoji={GUIDES[guide].icon} size={30} /></div>
            <h3 style={{ fontSize: 17, fontWeight: 800, marginBottom: 4, paddingRight: 28 }}>
              {GUIDES[guide].title}
            </h3>
            <p style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 14, lineHeight: 1.5 }}>
              {GUIDES[guide].intro}
            </p>
            {GUIDES[guide].steps.map((s, i) => (
              <div key={i} className="guide-step">
                <span className="gs-num">{i + 1}</span>
                <span>{s}</span>
              </div>
            ))}
            <a
              href={botLink}
              target={tg ? '_self' : '_blank'}
              rel="noreferrer"
              className="btn btn-primary"
              style={{ textDecoration: 'none', marginTop: 16, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 8 }}
            >
              ✈️ Botda sinab ko'rish
            </a>
          </div>
        </div>
      )}
    </div>
  )
}
