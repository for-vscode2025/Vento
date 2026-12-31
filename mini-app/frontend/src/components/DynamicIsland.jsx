import { useState, useEffect } from 'react'

function pad(n) { return String(n).padStart(2, '0') }

function uzDate(ts) {
  try {
    return new Date(ts).toLocaleDateString('uz-UZ', {
      weekday: 'long', day: 'numeric', month: 'long',
    })
  } catch { return '' }
}

function uzTime(ts) {
  const d = new Date(ts)
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

// iOS 26 Dynamic Island — live status pill at the top of the Home Screen
export default function DynamicIsland({ user, balance }) {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])

  const name = user?.first_name || 'Foydalanuvchi'

  return (
    <div className="dynamic-island" aria-label="Holat paneli">
      <div className="di-left">
        <span className="di-dot" />
        <span className="di-status">Vento • Onlayn</span>
      </div>
      <div className="di-right">
        {balance != null && (
          <span className="di-balance">🪙 {balance}</span>
        )}
        <span className="di-clock">{uzTime(now)}</span>
        <span className="di-name">{name}</span>
      </div>
    </div>
  )
}

export { uzDate }
