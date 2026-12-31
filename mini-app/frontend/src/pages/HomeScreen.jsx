import { useNavigate } from 'react-router-dom'
import { useState, useEffect } from 'react'
import DynamicIsland, { uzDate } from '../components/DynamicIsland'
import { dashboardApi } from '../api'

const APPS = [
  { id: 'vencoin',  name: 'VenCoin',      route: '/vencoin',   emoji: '💰', gradient: 'linear-gradient(160deg,#fbbf24,#d97706)' },
  { id: 'tv',       name: 'VentoTV',      route: '/tv',        emoji: '📺', gradient: 'linear-gradient(160deg,#fb7185,#e11d48)' },
  { id: 'shop',     name: 'Do\'kon',      route: '/shop',      emoji: '🛒', gradient: 'linear-gradient(160deg,#fb923c,#ea580c)' },
  { id: 'devil',    name: 'Vento Devil',  route: '/devil',     emoji: '😈', gradient: 'linear-gradient(160deg,#f87171,#7f1d1d)' },
  { id: 'weather',  name: 'Ob-havo',      route: '/weather',   emoji: '🌤', gradient: 'linear-gradient(160deg,#7dd3fc,#0369a1)' },
  { id: 'calc',     name: 'Kalkulyator',  route: '/calculator',emoji: '🧮', gradient: 'linear-gradient(160deg,#cbd5e1,#475569)' },
  { id: 'settings', name: 'Sozlamalar',   route: '/settings',  emoji: '⚙️', gradient: 'linear-gradient(160deg,#a5b4fc,#4f46e5)' },
]

export default function HomeScreen({ user }) {
  const navigate = useNavigate()
  const [balance, setBalance] = useState(null)
  const [pressed, setPressed] = useState(null)

  useEffect(() => {
    dashboardApi.get()
      .then(r => setBalance(r.data?.vencoin ?? null))
      .catch(() => {})
  }, [])

  const name = user?.first_name || 'Foydalanuvchi'

  return (
    <div className="ios-home">
      <DynamicIsland user={user} balance={balance} />

      <div className="ios-home-head">
        <div>
          <div className="ios-home-greet">Salom, {name}</div>
          <div className="ios-home-date">{uzDate(Date.now())}</div>
        </div>
        {balance != null && (
          <div className="ios-home-balance glass-sm">🪙 {balance}</div>
        )}
      </div>

      <div className="ios-app-grid">
        {APPS.map(app => (
          <button
            key={app.id}
            className={`ios-app ${pressed === app.id ? 'pressed' : ''}`}
            onClick={() => navigate(app.route)}
            onTouchStart={() => setPressed(app.id)}
            onTouchEnd={() => setPressed(null)}
            onMouseDown={() => setPressed(app.id)}
            onMouseUp={() => setPressed(null)}
            onMouseLeave={() => setPressed(null)}
          >
            <span className="ios-squircle" style={{ background: app.gradient }}>
              <span className="ios-squircle-emoji">{app.emoji}</span>
            </span>
            <span className="ios-app-label">{app.name}</span>
          </button>
        ))}
      </div>

      <div className="ios-home-foot">Vento • iOS 26 Glass</div>
    </div>
  )
}
