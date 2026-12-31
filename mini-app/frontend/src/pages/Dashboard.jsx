import { Link } from 'react-router-dom'
import { useState, useEffect, useRef, useCallback } from 'react'
import {
  dashboardApi, checkinApi, giftsApi, vencoinApi,
  profileApi, privacyApi, communityApi, loginApi,
} from '../api'
import {
  CoinIcon, FlameIcon, FreezeIcon, GiftIcon, CalendarIcon,
  ShieldIcon, LinkIcon, CrownIcon, SnowIcon, CheckIcon, CloseIcon,
  HomeIcon, UserIcon, TrophyIcon, ChartIcon, StarIcon, BagIcon,
  KeyboardIcon, WrenchIcon, PaletteIcon, CakeIcon, GearIcon,
} from '../components/icons'
import { THEMES, THEME_ORDER, getTheme, applyTheme } from '../themes'
import AppleEmoji, { RichEmoji } from '../components/AppleEmoji'

const DAY_REWARDS = [1, 1, 1, 1, 2, 2, 3]

function pad(n) { return String(n).padStart(2, '0') }

function useNow(intervalMs = 1000) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs)
    return () => clearInterval(id)
  }, [intervalMs])
  return now
}

function fmtHMS(sec) {
  sec = Math.max(0, Math.floor(sec))
  return `${pad(Math.floor(sec / 3600))}:${pad(Math.floor((sec % 3600) / 60))}:${pad(sec % 60)}`
}

function fmtDHMS(sec) {
  sec = Math.max(0, Math.floor(sec))
  const d = Math.floor(sec / 86400)
  const h = Math.floor((sec % 86400) / 3600)
  const m = Math.floor((sec % 3600) / 60)
  const s = sec % 60
  return `${pad(d)} : ${pad(h)} : ${pad(m)} : ${pad(s)}`
}

function confetti() {
  const colors = ['#34d399', '#22d3ee', '#a78bfa', '#fbbf24', '#f472b6', '#fff']
  for (let i = 0; i < 36; i++) {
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

export default function Dashboard({ user, onStartLogin }) {
  const [dash, setDash] = useState(null)
  const [community, setCommunity] = useState(null)
  const [sessionStatus, setSessionStatus] = useState(null)
  const [giftCatalog, setGiftCatalog] = useState([])
  const [myGifts, setMyGifts] = useState([])
  const [modal, setModal] = useState(null) // 'gifts' | 'birthday' | null
  const [giftTab, setGiftTab] = useState('catalog')
  const [toast, setToast] = useState(null)
  const [busy, setBusy] = useState(false)
  const [snowOn, setSnowOn] = useState(true)
  const [theme, setTheme] = useState(getTheme())
  const [selectedGift, setSelectedGift] = useState(null)
  const [receiver, setReceiver] = useState('')
  const [giftMsg, setGiftMsg] = useState('')
  const [transferAmt, setTransferAmt] = useState('')
  const [transferSettings, setTransferSettings] = useState({ fee_percent: 5, min_amount: 1 })
  const [bdayForm, setBdayForm] = useState({ birthday: '', first_name: '', last_name: '' })
  const now = useNow(1000)
  const toastTimer = useRef(null)

  const showToast = useCallback((msg, isErr = false) => {
    setToast({ msg, isErr })
    clearTimeout(toastTimer.current)
    toastTimer.current = setTimeout(() => setToast(null), 3200)
  }, [])

  const loadAll = useCallback(() => {
    dashboardApi.get().then(r => setDash(r.data)).catch(e => showToast(e.response?.data?.detail || 'Dashboard xatosi', true))
    communityApi.stats().then(r => setCommunity(r.data)).catch(() => {})
    loginApi.status().then(r => setSessionStatus(r.data)).catch(() => {})
    giftsApi.catalog().then(r => setGiftCatalog(r.data.gifts || [])).catch(() => {})
    giftsApi.my().then(r => setMyGifts(r.data.received || [])).catch(() => {})
    vencoinApi.settings().then(r => {
      setTransferSettings({
        fee_percent: r.data.fee_percent ?? 5,
        min_amount: r.data.min_amount ?? 1,
      })
    }).catch(() => {})
  }, [showToast])

  useEffect(() => { loadAll() }, [loadAll])

  // snow state sync
  useEffect(() => {
    const onState = (e) => setSnowOn(!!e.detail)
    window.addEventListener('vento:snow-state', onState)
    return () => window.removeEventListener('vento:snow-state', onState)
  }, [])

  // theme sync
  useEffect(() => {
    const onTheme = (e) => setTheme(e.detail)
    window.addEventListener('vento:theme', onTheme)
    return () => window.removeEventListener('vento:theme', onTheme)
  }, [])

  const pickTheme = (id) => {
    setTheme(applyTheme(id))
  }

  const toggleSnow = () => {
    window.dispatchEvent(new CustomEvent('vento:snow-set', { detail: !snowOn }))
  }

  // Live countdown: anchor to a deadline so it ticks every second (hooks must stay above early return)
  const claimDeadlineRef = useRef(null)
  useEffect(() => {
    if (dash?.next_claim_in_sec != null) {
      claimDeadlineRef.current = Date.now() + dash.next_claim_in_sec * 1000
    }
  }, [dash])

  if (!dash) {
    return <div className="page"><div className="loading-screen" style={{ height: '60vh' }}><div className="spinner" /></div></div>
  }

  const name = dash.first_name || user?.first_name || 'Foydalanuvchi'
  const streakDay = dash.streak_days || 0
  const claimIn = claimDeadlineRef.current
    ? Math.max(0, Math.floor((claimDeadlineRef.current - now) / 1000))
    : (dash.next_claim_in_sec ?? 0)
  // Filter out already-elapsed events — only highlight the next upcoming one
  const rawEvent = dash.next_event
  const nextEvent = rawEvent && (rawEvent.seconds_left ?? 0) > 0 ? rawEvent : null
  const upcomingHoliday = !nextEvent
    ? (dash.holidays || []).find(h => (h.days_left ?? 0) > 0) || null
    : null
  const isAdmin = !!user?.is_admin
  const hasSession = dash.has_session ?? sessionStatus?.has_session ?? null
  const fmtVc = (v) => {
    const n = Math.round((parseFloat(v) || 0) * 100) / 100
    if (n === Math.floor(n)) return String(Math.floor(n))
    return n.toFixed(2).replace(/0+$/, '').replace(/\.$/, '')
  }
  const feePct = isAdmin ? 0 : (transferSettings.fee_percent ?? 5)
  const transferAmount = parseFloat(transferAmt.replace(',', '.')) || 0
  const transferFee = transferAmount > 0 ? Math.round(transferAmount * feePct / 100 * 100) / 100 : 0
  const transferNet = transferAmount > 0 ? Math.round((transferAmount - transferFee) * 100) / 100 : 0
  const transferTotal = transferAmount
  const minAmt = transferSettings.min_amount ?? 1

  const doCheckin = async () => {
    if (busy) return
    if (hasSession === false) {
      showToast('⚠️ Bonus olish uchun avval Telegram sessiyangizni ulang!', true)
      setTimeout(() => onStartLogin?.(), 900)
      return
    }
    setBusy(true)
    try {
      const r = await checkinApi.claim()
      if (r.data.status === 'ok') {
        confetti()
        showToast(`🎉 +${r.data.earned} VenCoin! Streak: ${r.data.streak_days}-kun`)
        loadAll()
      } else {
        showToast(`⏳ Keyingi bonusgacha ${fmtHMS(r.data.next_claim_in_sec)}`, true)
      }
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const doBuyFreeze = async () => {
    if (busy) return
    setBusy(true)
    try {
      const r = await checkinApi.buyFreeze()
      showToast(`❄️ Muzlatgich olindi! (${r.data.streak_freezes}/${dash.freeze_max})`)
      loadAll()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const doSendGift = async () => {
    if (!selectedGift || !receiver.trim() || busy) return
    setBusy(true)
    try {
      const r = await giftsApi.send(receiver.trim(), selectedGift.id, giftMsg.trim() || undefined)
      showToast(`✅ ${r.data.gift.emoji} ${r.data.gift.name} yuborildi!`)
      setSelectedGift(null); setReceiver(''); setGiftMsg('')
      loadAll()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const doTransfer = async () => {
    if (!receiver.trim() || transferAmount < minAmt || busy) return
    setBusy(true)
    try {
      const r = await vencoinApi.transfer(receiver.trim(), transferAmount)
      showToast(`✅ ${fmtVc(r.data?.net_vc ?? transferNet)} 🪙 yuborildi!`)
      setReceiver(''); setTransferAmt('')
      loadAll()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const doSaveBirthday = async () => {
    if (!bdayForm.birthday.trim() || busy) return
    setBusy(true)
    try {
      const r = await profileApi.saveBirthday(
        bdayForm.birthday.trim(),
        bdayForm.first_name.trim() || undefined,
        bdayForm.last_name.trim() || undefined,
      )
      showToast(`🎂 Tug'ilgan kun saqlandi! +${r.data.reward} 🪙`)
      setModal(null)
      setBdayForm({ birthday: '', first_name: '', last_name: '' })
      loadAll()
    } catch (e) {
      showToast(e.response?.data?.detail || 'Xatolik', true)
    } finally { setBusy(false) }
  }

  const doTogglePrivacy = async (flag, current) => {
    const value = current ? 0 : 1
    try {
      await privacyApi.toggle(flag, value)
      setDash(d => ({ ...d, [flag]: value }))
    } catch {
      showToast('Saqlanmadi', true)
    }
  }

  return (
    <div className="page">
      {/* ===== Header ===== */}
      <div className="winter-hero glass snow-target" style={{ borderRadius: 20, padding: '18px 16px', marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
          {user?.photo_url
            ? <img src={user.photo_url} alt="" className="avatar" style={{ width: 52, height: 52, borderRadius: '50%', border: '2px solid rgba(255,255,255,0.35)', objectFit: 'cover' }} />
            : <div style={{ width: 52, height: 52, borderRadius: '50%', background: 'rgba(255,255,255,0.14)', border: '2px solid rgba(255,255,255,0.3)', display: 'flex', alignItems: 'center', justifyContent: 'center' }}><SnowIcon size={26} /></div>
          }
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 17, fontWeight: 700, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>Salom, {name}! 👋</div>
            <div style={{ fontSize: 12, color: 'rgba(255,255,255,0.6)', marginTop: 2 }}>
              {dash.birthday
                ? <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}><CakeIcon size={13} /> {dash.birthday}</span>
                : 'Vento qish sehriga xush kelibsiz'}
            </div>
          </div>
          <span className="vc-pill snow-target"><CoinIcon size={16} />{dash.vencoin}</span>
        </div>
        <div style={{ display: 'flex', gap: 8, marginTop: 14, flexWrap: 'wrap' }}>
          <button className={`snow-toggle ${snowOn ? 'on' : ''}`} onClick={toggleSnow}>
            <SnowIcon size={14} /> Qor
          </button>
          {hasSession === false && (
            <button className="snow-toggle" style={{ borderColor: 'rgba(251,191,36,0.5)', color: '#fde68a' }} onClick={onStartLogin}>
              <LinkIcon size={14} /> Sessiya ulash
            </button>
          )}
          {hasSession === true && (
            <button
              className="snow-toggle"
              onClick={onStartLogin}
              style={{
                borderColor: 'rgba(34,197,94,0.6)',
                color: '#bbf7d0',
                boxShadow: '0 0 14px rgba(34,197,94,0.35)',
              }}
            >
              <CheckIcon size={13} /> Sessiya faol
            </button>
          )}
          {isAdmin && <span className="snow-toggle" style={{ cursor: 'default', borderColor: 'rgba(192,132,252,0.5)', color: '#e9d5ff' }}><CrownIcon size={13} /> Admin</span>}
        </div>
      </div>

      {/* ===== 7-Day Streak Strip ===== */}
      <div className="glass snow-target" style={{ padding: 14, marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <FlameIcon size={20} />
            <span style={{ fontWeight: 700, fontSize: 14 }}>7-Kunlik Streak</span>
          </div>
          <span className="vc-pill" style={{ fontSize: 12, padding: '4px 10px' }}>
            <FlameIcon size={14} /> {streakDay > 0 ? `${streakDay}/7` : '0/7'}
          </span>
        </div>

        <div className="streak-strip" style={{ marginBottom: 12 }}>
          {DAY_REWARDS.map((reward, i) => {
            const dayNum = i + 1
            const claimed = streakDay > 0 && dayNum <= streakDay
            const isNext = dayNum === (streakDay % 7) + 1
            return (
              <div
                key={dayNum}
                className={`day-card snow-target ${claimed ? 'claimed' : ''} ${isNext && !claimed ? 'current' : ''}`}
                style={{ animationDelay: `${i * 40}ms` }}
              >
                <div className="day-num">{dayNum}-kun</div>
                <div className="day-reward" style={{ color: reward >= 3 ? '#fde68a' : reward === 2 ? '#7dd3fc' : '#a7f3d0' }}>
                  +{reward}
                </div>
                <div style={{ fontSize: 9, marginTop: 2, color: 'var(--text-muted)', display: 'flex', justifyContent: 'center' }}>
                  {claimed ? <CheckIcon size={11} /> : isNext ? <span style={{ width: 5, height: 5, borderRadius: '50%', background: '#7dd3fc', display: 'inline-block' }} /> : null}
                </div>
              </div>
            )
          })}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10, flexWrap: 'wrap' }}>
          <div>
            <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>Keyingi bonusgacha</div>
            <div className="countdown" style={{ fontSize: 18, color: '#7dd3fc' }}>{fmtHMS(claimIn)}</div>
          </div>
          <div style={{ display: 'flex', gap: 8 }}>
            <button
              className="btn btn-primary snow-target"
              style={{ width: 'auto', padding: '10px 18px', fontSize: 13, opacity: claimIn > 0 ? 0.65 : 1 }}
              disabled={claimIn > 0 || busy}
              onClick={doCheckin}
            >
              <GiftIcon size={15} /> Bonus olish
            </button>
            <button
              className="btn snow-target"
              style={{ width: 'auto', padding: '10px 14px', fontSize: 12, background: 'rgba(125,211,252,0.12)', border: '1px solid rgba(125,211,252,0.35)', color: '#bae6fd', whiteSpace: 'nowrap', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', gap: 6 }}
              onClick={doBuyFreeze}
              disabled={busy || (!isAdmin && dash.streak_freezes >= dash.freeze_max)}
            >
              <FreezeIcon size={15} /> Muzlatgich ({dash.freeze_price}<CoinIcon size={11} />)
            </button>
          </div>
        </div>
        <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 8, display: 'flex', alignItems: 'center', gap: 5 }}>
          <FreezeIcon size={12} /> {dash.streak_freezes}/{dash.freeze_max} muzlatgich — 1 kunlik tanaffusni qoplaydi
        </div>
      </div>

      {/* ===== Holiday & Birthday Countdown ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 12 }}>
          <CalendarIcon size={20} />
          <span style={{ fontWeight: 700, fontSize: 14 }}>Eng yaqin bayram / tug'ilgan kun</span>
        </div>
        {nextEvent ? (
          <>
            <div style={{ fontSize: 15, fontWeight: 600, marginBottom: 10, display: 'flex', alignItems: 'center', gap: 6 }}>
              {nextEvent.type === 'birthday' ? <CakeIcon size={17} /> : <CalendarIcon size={17} />}
              {nextEvent.name}
            </div>
            <div className="countdown-row">
              {fmtDHMS(nextEvent.seconds_left).split(' : ').map((part, i) => (
                <span key={i} style={{ display: 'contents' }}>
                  {i > 0 && <span className="cd-sep">:</span>}
                  <span className="cd-box">{part}</span>
                </span>
              ))}
            </div>
            <div style={{ fontSize: 10, color: 'var(--text-muted)', textAlign: 'center', marginTop: 6 }}>KUN : SOAT : DAQIQA : SONIYA</div>
          </>
        ) : upcomingHoliday ? (
          <div style={{ fontSize: 15, fontWeight: 600, display: 'flex', alignItems: 'center', gap: 6 }}>
            <CalendarIcon size={17} /> {upcomingHoliday.name}
            <span style={{ marginLeft: 'auto', fontSize: 12, color: 'var(--text-muted)' }}>{upcomingHoliday.days_left} kundan keyin</span>
          </div>
        ) : (
          <div style={{ color: 'var(--text-muted)', fontSize: 13 }}>Ma'lumot yo'q</div>
        )}

        {dash.holidays?.length > 0 && (
          <div style={{ marginTop: 12 }}>
            {dash.holidays.slice(0, 6).map(h => (
              <span key={h.id} className="holiday-chip">{h.name} · {h.days_left}k</span>
            ))}
          </div>
        )}

        {!dash.birthday_locked && (
          <button
            className="btn btn-primary snow-target"
            style={{ marginTop: 14, padding: '11px', fontSize: 13 }}
            onClick={() => setModal('birthday')}
          >
            <CakeIcon size={15} /> Tug'ilgan kunni saqlash (+{5}<CoinIcon size={12} />)
          </button>
        )}
        {dash.birthday_locked && dash.birthday && (
          <div style={{ marginTop: 10, fontSize: 12, color: '#a7f3d0', display: 'flex', alignItems: 'center', gap: 5 }}>
            <CheckIcon size={13} /> Tug'ilgan kun: {dash.birthday} saqlangan
          </div>
        )}
      </div>

      {/* ===== Gifts & Transfer ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 12 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <GiftIcon size={20} />
            <span style={{ fontWeight: 700, fontSize: 14 }}>Sovg'alar & Transfer</span>
          </div>
          <button className="snow-toggle" onClick={() => setModal('gifts')}>Ochish →</button>
        </div>
        <div className="gift-grid">
          {giftCatalog.slice(0, 4).map(g => (
            <div key={g.id} className="gift-cell snow-target" onClick={() => { setSelectedGift(g); setModal('gifts'); setGiftTab('catalog') }}>
              <div className="gift-emoji" style={{ display: 'flex', justifyContent: 'center' }}><AppleEmoji emoji={g.emoji} size={34} /></div>
              <div className="gift-name">{g.name}</div>
              <div className="gift-price">{g.price} <CoinIcon size={10} /></div>
            </div>
          ))}
        </div>
        {myGifts.length > 0 && (
          <div style={{ marginTop: 12 }}>
            <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 6 }}>Oxirgi sovg'alar:</div>
            {myGifts.slice(0, 3).map(g => (
              <div key={g.id} className="lb-row" style={{ padding: '6px 0' }}>
                <span style={{ fontSize: 16, display: 'inline-flex' }}>{g.gift_emoji ? <AppleEmoji emoji={g.gift_emoji} size={22} /> : <GiftIcon size={18} />}</span>
                <span className="lb-name" style={{ fontSize: 12 }}>{g.gift_name} — {g.sender_id}</span>
                <span style={{ fontSize: 11, color: 'var(--text-muted)' }}>{g.message ? `"${g.message.slice(0, 30)}"` : ''}</span>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* ===== Community Stats & Leaderboard ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 12 }}>
          <CrownIcon size={20} />
          <span style={{ fontWeight: 700, fontSize: 14 }}>Hamjamiyat & Reyting</span>
        </div>
        {community && (
          <>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 8, marginBottom: 14 }}>
              <div className="stat-pill"><span className="sp-val">{community.total ?? 0}</span><span className="sp-lbl">Foydalanuvchi</span></div>
              <div className="stat-pill"><span className="sp-val" style={{ color: '#6ee7b7' }}>{community.active_5m ?? 0}</span><span className="sp-lbl">Onlayn (5 daq)</span></div>
              <div className="stat-pill"><span className="sp-val" style={{ color: '#fde68a' }}>{community.total_vencoin ?? 0}</span><span className="sp-lbl">Aylanma <CoinIcon size={10} /></span></div>
              <div className="stat-pill"><span className="sp-val" style={{ color: '#c4b5fd' }}>{community.treasury ?? 0}</span><span className="sp-lbl">G'azna</span></div>
            </div>
            {community.top?.length > 0 && (
              <div>
                <div style={{ fontSize: 12, fontWeight: 700, color: 'var(--text-muted)', marginBottom: 6, textTransform: 'uppercase', letterSpacing: '0.5px' }}>Top-7 Reyting</div>
                {community.top.map((u, i) => (
                  <div key={u.user_id} className="lb-row">
                    <span className={`lb-rank ${i < 3 ? `r${i + 1}` : ''}`}>{i + 1}</span>
                    <span className="lb-name">{u.first_name || u.username || `ID ${u.user_id}`}</span>
                    <span className="lb-coins">{u.vencoin} <CoinIcon size={11} /></span>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>

      {/* ===== Privacy Toggles ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
          <ShieldIcon size={20} />
          <span style={{ fontWeight: 700, fontSize: 14 }}>Maxfiylik</span>
        </div>
        <div className="priv-row">
          <div>
            <div className="priv-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}><GiftIcon size={14} /> Sovg'a qabul qilish</div>
            <div className="priv-sub">Boshqalar sizga sovg'a/transfer yubora oladi</div>
          </div>
          <button className={`switch ${dash.allow_gifts ? 'on' : ''}`} onClick={() => doTogglePrivacy('allow_gifts', dash.allow_gifts)} />
        </div>
        <div className="priv-row">
          <div>
            <div className="priv-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}><CalendarIcon size={14} /> Bayram bildirishnomalari</div>
            <div className="priv-sub">Bayram oldidan eslatma xabarlari</div>
          </div>
          <button className={`switch ${dash.notify_holidays ? 'on' : ''}`} onClick={() => doTogglePrivacy('notify_holidays', dash.notify_holidays)} />
        </div>
        <div className="priv-row">
          <div>
            <div className="priv-label" style={{ display: 'flex', alignItems: 'center', gap: 6 }}><CakeIcon size={14} /> Tug'ilgan kun (ochiq)</div>
            <div className="priv-sub">Tug'ilgan kuningiz do'stona ro'yxatda ko'rinadi</div>
          </div>
          <button className={`switch ${dash.public_birthday ? 'on' : ''}`} onClick={() => doTogglePrivacy('public_birthday', dash.public_birthday)} />
        </div>
      </div>

      {/* ===== Ko'rinish Mavzusi (Theme Selector) ===== */}
      <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
        <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 12, display: 'flex', alignItems: 'center', gap: 6 }}><PaletteIcon size={17} /> Ko'rinish Mavzusi</div>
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
                <div className="tt-check"><CheckIcon size={10} /></div>
              </button>
            )
          })}
        </div>
        <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 10 }}>
          {THEMES[theme]?.desc} — tanlov saqlanadi
        </div>
      </div>

      {/* ===== Quick actions ===== */}
      <p className="section-title">Tezkor harakatlar</p>
      <div className="quick-actions">
        <Link to="/subscription" className="action-btn glass-sm snow-target"><div className="action-icon"><StarIcon size={24} /></div><div className="action-label">Obuna</div></Link>
        <Link to="/commands" className="action-btn glass-sm snow-target"><div className="action-icon"><KeyboardIcon size={24} /></div><div className="action-label">Komandalar</div></Link>
        <Link to="/stats" className="action-btn glass-sm snow-target"><div className="action-icon"><ChartIcon size={24} /></div><div className="action-label">Statistika</div></Link>
        <Link to="/shop" className="action-btn glass-sm snow-target"><div className="action-icon"><BagIcon size={24} /></div><div className="action-label">Do'kon</div></Link>
        <Link to="/profile" className="action-btn glass-sm snow-target"><div className="action-icon"><UserIcon size={24} /></div><div className="action-label">Profil</div></Link>
        <Link to="/settings" className="action-btn glass-sm snow-target"><div className="action-icon"><GearIcon size={24} /></div><div className="action-label">Sozlamalar</div></Link>
        {user?.is_admin && <Link to="/admin" className="action-btn glass-sm snow-target"><div className="action-icon"><WrenchIcon size={24} /></div><div className="action-label">Admin</div></Link>}
      </div>

      {/* ===== Gifts Modal ===== */}
      {modal === 'gifts' && (
        <div className="modal-overlay" onClick={() => setModal(null)}>
          <div className="modal-sheet glass" onClick={e => e.stopPropagation()}>
            <div className="modal-head">
              <h3 style={{ display: 'flex', alignItems: 'center', gap: 8 }}><GiftIcon size={20} /> Sovg'alar & <CoinIcon size={18} /> Transfer</h3>
              <button className="modal-close" onClick={() => setModal(null)}><CloseIcon size={18} /></button>
            </div>

            <div className="tab-row">
              <button className={`tab-btn ${giftTab === 'catalog' ? 'active' : ''}`} onClick={() => setGiftTab('catalog')}><GiftIcon size={15} /> Sovg'alar</button>
              <button className={`tab-btn ${giftTab === 'transfer' ? 'active' : ''}`} onClick={() => setGiftTab('transfer')}><CoinIcon size={15} /> VenCoin</button>
              <button className={`tab-btn ${giftTab === 'history' ? 'active' : ''}`} onClick={() => setGiftTab('history')}>Tarix</button>
            </div>

            {giftTab === 'catalog' && (
              <>
                <div className="gift-grid" style={{ marginBottom: 14 }}>
                  {giftCatalog.map(g => (
                    <div
                      key={g.id}
                      className={`gift-cell snow-target ${selectedGift?.id === g.id ? 'current' : ''}`}
                      style={selectedGift?.id === g.id ? { borderColor: 'rgba(244,114,182,0.7)', boxShadow: '0 0 16px rgba(244,114,182,0.4)' } : {}}
                      onClick={() => setSelectedGift(selectedGift?.id === g.id ? null : g)}
                    >
                      <div className="gift-emoji" style={{ display: 'flex', justifyContent: 'center' }}><AppleEmoji emoji={g.emoji} size={34} /></div>
                      <div className="gift-name">{g.name}</div>
                      <div className="gift-price">{g.price} <CoinIcon size={10} /></div>
                    </div>
                  ))}
                </div>
                {selectedGift && (
                  <div style={{ animation: 'fadeIn 0.25s ease' }}>
                    <div className="input-group">
                      <label className="input-label">Qabul qiluvchi (@username yoki ID)</label>
                      <input className="input" placeholder="@username yoki 123456" value={receiver} onChange={e => setReceiver(e.target.value)} />
                    </div>
                    <div className="input-group">
                      <label className="input-label">Tabrik xabari (ixtiyoriy)</label>
                      <input className="input" placeholder="Tabriklayman! 🎉" value={giftMsg} onChange={e => setGiftMsg(e.target.value)} maxLength={500} />
                    </div>
                    <button className="btn btn-primary snow-target" disabled={busy || !receiver.trim()} onClick={doSendGift}>
                      <GiftIcon size={16} /> Yuborish — {selectedGift.price} <CoinIcon size={12} />
                    </button>
                  </div>
                )}
              </>
            )}

            {giftTab === 'transfer' && (
              <div>
                <div className="vc-pill" style={{ marginBottom: 14 }}><CoinIcon size={16} /> Balans: {dash.vencoin}</div>
                <div className="input-group">
                  <label className="input-label">Qabul qiluvchi (@username yoki ID)</label>
                  <input className="input" placeholder="@username yoki 123456" value={receiver} onChange={e => setReceiver(e.target.value)} />
                </div>
                <div className="input-group">
                  <label className="input-label">Miqdor (min {fmtVc(minAmt)})</label>
                  <input className="input" type="number" step="0.01" min={minAmt} placeholder="10" value={transferAmt} onChange={e => setTransferAmt(e.target.value)} />
                </div>
                {transferAmount > 0 && (
                  <div className="glass-sm" style={{ padding: 12, marginBottom: 12, fontSize: 13 }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
                      <span>Yuboriladi:</span><span>{fmtVc(transferAmount)} <CoinIcon size={11} /></span>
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
                      ℹ️ Komissiya: {fmtVc(feePct)}% | Minimal: {fmtVc(minAmt)} 🪙
                    </div>
                  </div>
                )}
                <button className="btn btn-primary snow-target" disabled={busy || !receiver.trim() || transferAmount < minAmt} onClick={doTransfer}>
                  <CoinIcon size={16} /> Transfer qilish
                </button>
              </div>
            )}

            {giftTab === 'history' && (
              <div>
                {myGifts.length === 0 && <div style={{ color: 'var(--text-muted)', fontSize: 13, textAlign: 'center', padding: '20px 0' }}>Hozircha sovg'alar yo'q</div>}
                {myGifts.map(g => (
                  <div key={g.id} className="lb-row">
                    <span style={{ fontSize: 20, display: 'inline-flex' }}>{g.gift_emoji ? <AppleEmoji emoji={g.gift_emoji} size={24} /> : <GiftIcon size={20} />}</span>
                    <div style={{ flex: 1, minWidth: 0 }}>
                      <div className="lb-name">{g.gift_name}</div>
                      <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                        {g.sender_id} dan · {g.message ? `"${g.message.slice(0, 40)}"` : 'xabarsiz'}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* ===== Birthday Modal ===== */}
      {modal === 'birthday' && (
        <div className="modal-overlay" onClick={() => setModal(null)}>
          <div className="modal-sheet glass" onClick={e => e.stopPropagation()}>
            <div className="modal-head">
              <h3 style={{ display: 'flex', alignItems: 'center', gap: 8 }}><CakeIcon size={20} /> Tug'ilgan kun</h3>
              <button className="modal-close" onClick={() => setModal(null)}><CloseIcon size={18} /></button>
            </div>
            <p style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 14 }}>
              Bir marta saqlanadi — keyin o'zgartirib bo'lmaydi. +{5}<CoinIcon size={11} /> bonus!
            </p>
            <div className="input-group">
              <label className="input-label">Tug'ilgan kun (KK.OO yoki KK.OO.YYYY)</label>
              <input className="input" placeholder="25.12" value={bdayForm.birthday} onChange={e => setBdayForm(f => ({ ...f, birthday: e.target.value }))} />
            </div>
            <div className="input-group">
              <label className="input-label">Ism (ixtiyoriy)</label>
              <input className="input" placeholder="Ismingiz" value={bdayForm.first_name} onChange={e => setBdayForm(f => ({ ...f, first_name: e.target.value }))} />
            </div>
            <div className="input-group">
              <label className="input-label">Familiya (ixtiyoriy)</label>
              <input className="input" placeholder="Familiyangiz" value={bdayForm.last_name} onChange={e => setBdayForm(f => ({ ...f, last_name: e.target.value }))} />
            </div>
            <button className="btn btn-primary snow-target" disabled={busy || !bdayForm.birthday.trim()} onClick={doSaveBirthday}>
              <CakeIcon size={16} /> Saqlash (+5 <CoinIcon size={12} />)
            </button>
          </div>
        </div>
      )}

      {/* ===== Toast ===== */}
      {toast && (
        <div className="toast-wrapper">
          <div className={`toast ${toast.isErr ? 'error' : ''}`}><RichEmoji text={toast.msg} size={14} /></div>
        </div>
      )}
    </div>
  )
}
