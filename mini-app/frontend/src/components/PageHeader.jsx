import { useEffect, useState } from 'react'
import { dashboardApi } from '../api'
import AppleEmoji from './AppleEmoji'
import { CoinIcon } from './icons'

// Unified frosted-glass page header: icon badge + title + subtitle + VenCoin pill.
export default function PageHeader({ icon, title, subtitle, showBalance = true }) {
  const [balance, setBalance] = useState(null)

  useEffect(() => {
    if (!showBalance) return
    dashboardApi.get()
      .then(r => setBalance(r.data?.vencoin))
      .catch(() => {})
  }, [showBalance])

  return (
    <div className="page-header-card glass snow-target">
      <div className="ph-left">
        <div className="ph-badge">
          {typeof icon === 'string' ? <AppleEmoji emoji={icon} size={26} /> : icon}
        </div>
        <div>
          <h1 className="ph-title">{title}</h1>
          {subtitle && <p className="ph-sub">{subtitle}</p>}
        </div>
      </div>
      {showBalance && balance != null && (
        <div className="vc-pill ph-balance"><CoinIcon size={14} />{balance}</div>
      )}
    </div>
  )
}
