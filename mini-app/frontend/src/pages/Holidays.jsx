import { useState, useEffect, useCallback } from 'react'
import { dashboardApi, profileApi } from '../api'
import PageHeader from '../components/PageHeader'
import AppleEmoji, { RichEmoji } from '../components/AppleEmoji'
import { CalendarIcon, CakeIcon, CoinIcon } from '../components/icons'

function pad(n) { return String(n).padStart(2, '0') }

function splitDHMS(sec) {
  sec = Math.max(0, Math.floor(sec))
  return {
    d: pad(Math.floor(sec / 86400)),
    h: pad(Math.floor((sec % 86400) / 3600)),
    m: pad(Math.floor((sec % 3600) / 60)),
    s: pad(sec % 60),
  }
}

export default function Holidays() {
  const [dash, setDash] = useState(null)
  const [now, setNow] = useState(Date.now())
  const [bdayOpen, setBdayOpen] = useState(false)
  const [bdayVal, setBdayVal] = useState('')
  const [busy, setBusy] = useState(false)
  const [toast, setToast] = useState(null)

  const load = useCallback(() => {
    dashboardApi.get().then(r => setDash(r.data)).catch(() => {})
  }, [])

  useEffect(() => { load() }, [load])
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])

  const liveSec = dash?.next_event ? Math.max(0, (dash.next_event.ts || 0) - Math.floor(now / 1000)) : 0
  const cd = splitDHMS(liveSec)

  return (
    <div className="page">
      <PageHeader icon="🎉" title="Bayramlar" subtitle="O'zbekiston bayramlari va tug'ilgan kunlar" />

      {/* ===== Personal birthday card ===== */}
      {dash && (
        dash.birthday_locked ? (
          <div className="glass snow-target" style={{ padding: 14, marginBottom: 16, display: 'flex', alignItems: 'center', gap: 10 }}>
            <div className="earn-ico"><CakeIcon size={20} /></div>
            <div style={{ flex: 1 }}>
              <div style={{ fontWeight: 700, fontSize: 14 }}>Tug'ilgan kuningiz</div>
              <div style={{ fontSize: 12, color: 'var(--text-muted)' }}>{dash.birthday} · do'stona ro'yxatda</div>
            </div>
            <AppleEmoji emoji="🎂" size={30} />
          </div>
        ) : bdayOpen ? (
          <div className="glass snow-target" style={{ padding: 14, marginBottom: 16 }}>
            <div className="input-group">
              <label className="input-label">Tug'ilgan kun (KK.OO yoki KK.OO.YYYY)</label>
              <input className="input" placeholder="25.12" value={bdayVal} onChange={e => setBdayVal(e.target.value)} />
            </div>
            <button
              className="btn btn-primary snow-target"
              disabled={busy || !bdayVal.trim()}
              onClick={async () => {
                setBusy(true)
                try {
                  await profileApi.saveBirthday(bdayVal.trim(), '', '')
                  setBdayOpen(false); setBdayVal('')
                  load()
                } catch (e) {
                  setToast({ m: e.response?.data?.detail || 'Xatolik', err: true })
                  setTimeout(() => setToast(null), 3000)
                } finally { setBusy(false) }
              }}
            >
              <CakeIcon size={16} /> Saqlash (+5 <CoinIcon size={11} />)
            </button>
          </div>
        ) : (
          <button
            className="btn btn-primary snow-target"
            style={{ marginBottom: 16, padding: '13px' }}
            onClick={() => setBdayOpen(true)}
          >
            <CakeIcon size={16} /> Tug'ilgan kunni saqlash (+5 <CoinIcon size={11} />)
          </button>
        )
      )}

      {/* ===== Nearest event hero with flip tiles ===== */}
      {dash?.next_event && (
        <div className="winter-hero glass snow-target" style={{ padding: 18, marginBottom: 16, borderRadius: 20 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 12 }}>
            {dash.next_event.type === 'birthday' ? <CakeIcon size={22} /> : <CalendarIcon size={22} />}
            <span style={{ fontWeight: 700, fontSize: 15 }}>{dash.next_event.name}</span>
          </div>
          <div className="cd-tiles">
            <div className="cd-tile"><div className="dt-num">{cd.d}</div><div className="dt-lbl">Kun</div></div>
            <div className="cd-tile"><div className="dt-num">{cd.h}</div><div className="dt-lbl">Soat</div></div>
            <div className="cd-tile"><div className="dt-num">{cd.m}</div><div className="dt-lbl">Daqiqa</div></div>
            <div className="cd-tile"><div className="dt-num">{cd.s}</div><div className="dt-lbl">Soniya</div></div>
          </div>
        </div>
      )}

      {/* ===== Holidays list ===== */}
      <div className="glass snow-target" style={{ padding: 8 }}>
        {(dash?.holidays || []).map(h => (
          <div key={h.id} className="lb-row">
            <span style={{ width: 34, display: 'inline-flex', justifyContent: 'center' }}>
              <AppleEmoji emoji={h.days_left <= 7 ? '🎊' : '🎉'} size={28} />
            </span>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div className="lb-name">{h.name}</div>
              <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>{h.date_str}</div>
            </div>
            <span className="holiday-chip" style={{
              fontSize: 12, fontWeight: 700, padding: '4px 10px', borderRadius: 999,
              background: h.days_left <= 7 ? 'rgba(251,191,36,0.15)' : 'rgba(125,211,252,0.12)',
              border: `1px solid ${h.days_left <= 7 ? 'rgba(251,191,36,0.4)' : 'rgba(125,211,252,0.35)'}`,
              color: h.days_left <= 7 ? '#fde68a' : '#bae6fd',
            }}>
              {h.days_left} kun
            </span>
          </div>
        ))}
        {dash && !(dash.holidays || []).length && (
          <div style={{ color: 'var(--text-muted)', fontSize: 13, textAlign: 'center', padding: '24px 0' }}>Bayramlar topilmadi</div>
        )}
      </div>

      {dash?.next_birthday && (
        <div className="glass snow-target" style={{ padding: 14, marginTop: 14, fontSize: 13, display: 'flex', alignItems: 'center', gap: 8 }}>
          <CakeIcon size={18} />
          <span>Eng yaqin tug'ilgan kun: <b>{dash.next_birthday.name}</b> — {dash.next_birthday.days_left} kundan keyin</span>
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
