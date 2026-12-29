import { useState, useEffect, useCallback, useRef, lazy, Suspense } from 'react'
import { giftsApi, vencoinApi, usersApi, dashboardApi } from '../api'
import AppleEmoji, { RichEmoji } from '../components/AppleEmoji'
import PageHeader from '../components/PageHeader'

// three.js is heavy — lazy-load so it only ships/loads on the Gifts page
const Gift3DCanvas = lazy(() => import('../components/Gift3DCanvas'))
const Gift3DLazy = (props) => (
  <Suspense fallback={<AppleEmoji emoji={props.fallbackEmoji || '🎁'} size={props.size || 72} />}>
    <Gift3DCanvas {...props} />
  </Suspense>
)
import { CoinIcon, GiftIcon, CheckIcon } from '../components/icons'

// Per-gift ambient glow colors (Telegram-collectible showcase)
const GLOW_BY_EMOJI = {
  '🌹': '#f43f5e', '💐': '#f43f5e', '🌷': '#fb7185', '💮': '#f472b6',
  '🎂': '#fbbf24', '🧁': '#f9a8d4', '🍰': '#fda4af', '🎈': '#fb7185',
  '💎': '#22d3ee', '💍': '#67e8f9', '🔮': '#a78bfa',
  '👑': '#c084fc', '🏆': '#fde047', '🎖️': '#fbbf24', '🥇': '#fde047',
}
function giftGlow(emoji) {
  for (const [k, v] of Object.entries(GLOW_BY_EMOJI)) {
    if (String(emoji || '').includes(k.replace(/️/g, ''))) return v
  }
  return '#f472b6'
}

// Map gift emoji -> procedural 3D model type
function giftType(emoji) {
  const e = String(emoji || '')
  if (e.includes('💎') || e.includes('💍')) return 'diamond'
  if (e.includes('👑') || e.includes('🏆')) return 'crown'
  if (e.includes('🎂') || e.includes('🧁') || e.includes('🍰')) return 'cake'
  if (e.includes('🌹') || e.includes('💐') || e.includes('🌷') || e.includes('💮')) return 'rose'
  return 'box'
}

function TiltCard({ emoji, children, className = '', onClick, selected }) {
  const ref = useRef(null)
  const spinRef = useRef(false)
  const glow = giftGlow(emoji)

  const onMove = (e) => {
    const el = ref.current
    if (!el || spinRef.current) return
    const r = el.getBoundingClientRect()
    const px = (e.clientX - r.left) / r.width - 0.5
    const py = (e.clientY - r.top) / r.height - 0.5
    el.style.setProperty('--gx', `${((px + 0.5) * 100).toFixed(1)}%`)
    el.style.setProperty('--gy', `${((py + 0.5) * 100).toFixed(1)}%`)
    el.style.transform = `perspective(900px) rotateY(${px * 14}deg) rotateX(${-py * 12}deg) translateY(-6px) scale(1.04)`
  }
  const onLeave = () => {
    if (ref.current && !spinRef.current) ref.current.style.transform = ''
  }
  const handleClick = (e) => {
    const el = ref.current
    if (el && !spinRef.current) {
      spinRef.current = true
      el.classList.add('spinning')
      setTimeout(() => {
        el.classList.remove('spinning')
        spinRef.current = false
        el.style.transform = ''
      }, 700)
    }
    onClick?.(e)
  }
  return (
    <div
      ref={ref}
      className={`gift3d snow-target ${selected ? 'selected' : ''} ${className}`}
      style={{ '--glow': glow }}
      onClick={handleClick}
      onMouseMove={onMove}
      onMouseLeave={onLeave}
      onTouchMove={onMove}
      onTouchEnd={onLeave}
    >
      {children}
      <div className="g3-glare" />
    </div>
  )
}

export default function Gifts() {
  const [catalog, setCatalog] = useState([])
  const [received, setReceived] = useState([])
  const [convertPercent, setConvertPercent] = useState(85)
  const [tab, setTab] = useState('send')
  const [selected, setSelected] = useState(null)
  const [receiver, setReceiver] = useState('')
  const [msg, setMsg] = useState('')
  const [transferAmt, setTransferAmt] = useState('')
  const [balance, setBalance] = useState(null)
  const [isAdmin, setIsAdmin] = useState(false)
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useState(null)
  const [transferSettings, setTransferSettings] = useState({ fee_percent: 5, min_amount: 1 })

  const fmtVc = (v) => {
    const n = Math.round((parseFloat(v) || 0) * 100) / 100
    if (n === Math.floor(n)) return String(Math.floor(n))
    return n.toFixed(2).replace(/0+$/, '').replace(/\.$/, '')
  }

  const load = useCallback(() => {
    giftsApi.catalog().then(r => setCatalog(r.data.gifts || [])).catch(() => {})
    giftsApi.my().then(r => {
      setReceived(r.data.received || [])
      if (r.data.convert_percent) setConvertPercent(r.data.convert_percent)
    }).catch(() => {})
    dashboardApi.get().then(r => setBalance(r.data?.vencoin)).catch(() => {})
    usersApi.getMe().then(r => setIsAdmin(!!r.data?.is_admin)).catch(() => {})
    vencoinApi.settings().then(r => {
      setTransferSettings({
        fee_percent: r.data.fee_percent ?? 5,
        min_amount: r.data.min_amount ?? 1,
      })
      if (r.data.is_vip) setIsAdmin(true)
    }).catch(() => {})
  }, [])

  useEffect(() => { load() }, [load])

  const showToast = (m, err = false) => {
    setToast({ m, err })
    setTimeout(() => setToast(null), 3000)
  }

  const send = async () => {
    if (!selected || !receiver.trim() || busy) return
    setBusy(true)
    try {
      await giftsApi.send(receiver.trim(), selected.id, msg.trim() || undefined)
      showToast(`Yuborildi!`)
      setSelected(null); setReceiver(''); setMsg('')
      load()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const transfer = async () => {
    const amt = parseFloat(transferAmt.replace(',', '.')) || 0
    if (!receiver.trim() || amt < transferSettings.min_amount || busy) return
    setBusy(true)
    try {
      const r = await vencoinApi.transfer(receiver.trim(), amt)
      showToast(`✅ Transfer muvaffaqiyatli!`)
      setReceiver(''); setTransferAmt('')
      load()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const convertGift = async (giftId) => {
    if (busy) return
    setBusy(true)
    try {
      const r = await giftsApi.convert(giftId)
      showToast(`✅ +${fmtVc(r.data.converted_vc)} 🪙 aylantirildi!`)
      load()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const feePct = isAdmin ? 0 : transferSettings.fee_percent
  const transferAmtNum = parseFloat(transferAmt.replace(',', '.')) || 0
  const transferFee = transferAmtNum > 0 ? Math.round(transferAmtNum * feePct / 100 * 100) / 100 : 0
  const transferNet = transferAmtNum > 0 ? Math.round((transferAmtNum - transferFee) * 100) / 100 : 0
  const transferTotal = transferAmtNum

  return (
    <div className="page">
      <PageHeader icon="🎁" title="Sovg'alar" subtitle="Do'stlaringizga sovg'a va VenCoin yuboring" />

      <div className="tab-row">
        <button className={`tab-btn ${tab === 'send' ? 'active' : ''}`} onClick={() => setTab('send')}><GiftIcon size={14} /> Sovg'a yuborish</button>
        <button className={`tab-btn ${tab === 'transfer' ? 'active' : ''}`} onClick={() => setTab('transfer')}><CoinIcon size={14} /> VenCoin o'tkazish</button>
        <button className={`tab-btn ${tab === 'mine' ? 'active' : ''}`} onClick={() => setTab('mine')}>Mening sovg'alarim ({received.length})</button>
      </div>

      {tab === 'send' && (
        <>
          <div className="gift-grid gift3d-grid" style={{ marginBottom: 16 }}>
            {catalog.map(g => (
              <TiltCard
                key={g.id}
                emoji={g.emoji}
                selected={selected?.id === g.id}
                onClick={() => setSelected(selected?.id === g.id ? null : g)}
              >
                <div className="g3-stage">
                  <div className="g3-pedestal" />
                  <div className="g3-float" style={{ transform: 'translateZ(28px)' }}>
                    <Gift3DLazy type={giftType(g.emoji)} selected={selected?.id === g.id} size={72} fallbackEmoji={g.emoji} />
                  </div>
                </div>
                <div className="g3-name">{g.name}</div>
                <div className="g3-price"><CoinIcon size={11} />{fmtVc(g.price)}</div>
              </TiltCard>
            ))}
          </div>

          {selected && (
            <div className="glass snow-target" style={{ padding: 16, animation: 'fadeIn 0.25s ease' }}>
              <div className="input-group">
                <label className="input-label">Qabul qiluvchi (@username yoki ID)</label>
                <input className="input" placeholder="@username yoki 123456" value={receiver} onChange={e => setReceiver(e.target.value)} />
              </div>
              <div className="input-group">
                <label className="input-label">Tabrik xabari (ixtiyoriy)</label>
                <input className="input" placeholder="Tabriklayman!" value={msg} onChange={e => setMsg(e.target.value)} maxLength={500} />
              </div>
              <button className="btn btn-primary snow-target" disabled={busy || !receiver.trim()} onClick={send}>
                <GiftIcon size={16} /> Yuborish — {fmtVc(selected.price)} <CoinIcon size={12} />
              </button>
            </div>
          )}
        </>
      )}

      {tab === 'transfer' && (
        <div className="glass snow-target" style={{ padding: 16 }}>
          <div className="vc-pill" style={{ marginBottom: 14 }}><CoinIcon size={16} /> Balans: {balance ?? '—'}</div>
          <div className="input-group">
            <label className="input-label">Qabul qiluvchi (@username yoki ID)</label>
            <input className="input" placeholder="@username yoki 123456" value={receiver} onChange={e => setReceiver(e.target.value)} />
          </div>
          <div className="input-group">
            <label className="input-label">Miqdor (min {fmtVc(transferSettings.min_amount)})</label>
            <input className="input" type="number" step="0.01" min={transferSettings.min_amount} placeholder="10" value={transferAmt} onChange={e => setTransferAmt(e.target.value)} />
          </div>
          {transferAmtNum > 0 && (
            <div className="glass-sm" style={{ padding: 12, marginBottom: 12, fontSize: 13 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                <span>Yuboriladi:</span><span>{fmtVc(transferAmtNum)} <CoinIcon size={11} /></span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                <span>Komissiya {isAdmin ? '(VIP — 0)' : `(${fmtVc(feePct)}%)`}:</span>
                <span>{fmtVc(transferFee)} <CoinIcon size={11} /></span>
              </div>
              <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                <span>Qabul qiluvchi oladi:</span><span>{fmtVc(transferNet)} <CoinIcon size={11} /></span>
              </div>
              <div className="divider-frost" style={{ margin: '6px 0' }} />
              <div style={{ display: 'flex', justifyContent: 'space-between', fontWeight: 700 }}>
                <span>Jami yechiladi:</span><span style={{ color: '#fde68a' }}>{fmtVc(transferTotal)} <CoinIcon size={11} /></span>
              </div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 6 }}>
                ℹ️ Komissiya: {fmtVc(feePct)}% | Minimal: {fmtVc(transferSettings.min_amount)} 🪙
              </div>
            </div>
          )}
          <button className="btn btn-primary snow-target" disabled={busy || !receiver.trim() || transferAmtNum < transferSettings.min_amount} onClick={transfer}>
            <CoinIcon size={16} /> Transfer qilish
          </button>
        </div>
      )}

      {tab === 'mine' && (
        <div className="glass snow-target" style={{ padding: 8 }}>
          {received.length === 0 && (
            <div style={{ color: 'var(--text-muted)', fontSize: 13, textAlign: 'center', padding: '30px 10px' }}>
              Hozircha sovg'alar yo'q
            </div>
          )}
          {received.map(g => (
            <div key={g.id} className="lb-row" style={{ flexDirection: 'column', alignItems: 'stretch', gap: 8 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ width: 40, height: 40, display: 'inline-flex', justifyContent: 'center', alignItems: 'center' }}>
                  {g.gift_emoji
                    ? <Gift3DLazy type={giftType(g.gift_emoji)} size={38} fallbackEmoji={g.gift_emoji} />
                    : <GiftIcon size={24} />}
                </span>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div className="lb-name">{g.gift_name}</div>
                  <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                    {g.sender_id} dan{g.message ? ` · "${g.message.slice(0, 40)}"` : ''}
                  </div>
                </div>
                {g.status === 'active' ? (
                  <span style={{ fontSize: 11, color: '#6ee7b7' }}>Faol</span>
                ) : (
                  <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>✅ +{fmtVc(g.converted_vc)} 🪙</span>
                )}
              </div>
              {g.status === 'active' && (
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', paddingLeft: 48 }}>
                  <span style={{ fontSize: 12, color: 'var(--text-muted)' }}>
                    {fmtVc(g.price_vc)} 🪙 → +{fmtVc(g.converted_preview ?? 0)} 🪙 ({convertPercent}%)
                  </span>
                  <button
                    className="btn btn-primary"
                    style={{ padding: '6px 14px', fontSize: 12 }}
                    disabled={busy}
                    onClick={() => convertGift(g.id)}
                  >
                    🪙 Aylantirish
                  </button>
                </div>
              )}
            </div>
          ))}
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
