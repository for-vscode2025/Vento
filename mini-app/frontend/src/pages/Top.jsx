import { useState, useEffect } from 'react'
import { communityApi } from '../api'
import PageHeader from '../components/PageHeader'
import AppleEmoji from '../components/AppleEmoji'
import { CoinIcon, TrophyIcon } from '../components/icons'

const MEDALS = ['🥇', '🥈', '🥉']
const PODIUM_CLS = ['p1', 'p2', 'p3']
const PODIUM_ORDER = [1, 0, 2] // visual order: silver(2nd), gold(1st), bronze(3rd)

function PodiumUser({ u, rank }) {
  const name = u.first_name || u.username || `ID ${u.user_id}`
  return (
    <div className={`pedestal ${PODIUM_CLS[rank - 1]}`}>
      <div className="p-medal"><AppleEmoji emoji={MEDALS[rank - 1]} size={rank === 1 ? 46 : 36} /></div>
      <div className="p-rank">#{rank}</div>
      <div className="p-name">{name}</div>
      <div className="p-coins"><CoinIcon size={11} />{u.vencoin}</div>
    </div>
  )
}

export default function Top() {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(false)

  useEffect(() => {
    communityApi.stats()
      .then(r => setData(r.data))
      .catch(() => setErr(true))
  }, [])

  const top = data?.top || []
  const podium = top.slice(0, 3)
  const rest = top.slice(3, 7)

  return (
    <div className="page">
      <PageHeader icon="🏆" title="TOP Reyting" subtitle="Eng ko'p VenCoin to'plagan foydalanuvchilar" />

      {err && <div className="card"><p style={{ color: 'var(--danger)' }}>Ma'lumot yuklanmadi</p></div>}
      {!data && !err && <div className="loading-screen" style={{ height: '40vh' }}><div className="spinner" /></div>}

      {data && (
        <>
          <div className="glass snow-target" style={{ padding: 16, marginBottom: 16 }}>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 8 }}>
              <div className="stat-pill"><span className="sp-val">{data.total ?? 0}</span><span className="sp-lbl">Foydalanuvchi</span></div>
              <div className="stat-pill"><span className="sp-val" style={{ color: '#6ee7b7' }}>{data.active_5m ?? 0}</span><span className="sp-lbl">Onlayn</span></div>
              <div className="stat-pill"><span className="sp-val" style={{ color: '#fde68a' }}>{data.total_vencoin ?? 0}<CoinIcon size={12} /></span><span className="sp-lbl">Aylanma</span></div>
              <div className="stat-pill"><span className="sp-val" style={{ color: '#c4b5fd' }}>{data.treasury ?? 0}<CoinIcon size={12} /></span><span className="sp-lbl">G'azna</span></div>
            </div>
          </div>

          {podium.length > 0 && (
            <div className="glass snow-target" style={{ padding: '6px 12px 4px', marginBottom: 16 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '8px 4px 0' }}>
                <TrophyIcon size={18} />
                <span style={{ fontWeight: 700, fontSize: 14 }}>Eng boy TOP-3</span>
              </div>
              <div className="podium">
                {PODIUM_ORDER.map(orderIdx => {
                  const u = podium[orderIdx]
                  if (!u) return <div key={orderIdx} className="pedestal" style={{ visibility: 'hidden' }} />
                  return <PodiumUser key={u.user_id} u={u} rank={orderIdx + 1} />
                })}
              </div>
            </div>
          )}

          <div className="glass snow-target" style={{ padding: '8px 16px' }}>
            {rest.length === 0 && podium.length === 0 && (
              <div style={{ color: 'var(--text-muted)', fontSize: 13, textAlign: 'center', padding: '24px 0' }}>Hozircha reyting bo'sh</div>
            )}
            {rest.map((u, i) => {
              const rank = i + 4
              return (
                <div key={u.user_id} className="lb-row">
                  <span className={`lb-rank`}>{rank}</span>
                  <span className="lb-name">{u.first_name || u.username || `ID ${u.user_id}`}</span>
                  <span className="lb-coins">{u.vencoin} <CoinIcon size={11} /></span>
                </div>
              )
            })}
          </div>
        </>
      )}
    </div>
  )
}
