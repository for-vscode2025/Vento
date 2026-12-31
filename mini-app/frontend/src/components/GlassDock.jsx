import { NavLink } from 'react-router-dom'
import { CoinIcon, TvIcon, BagIcon, GearIcon } from './icons'

const ITEMS = [
  { to: '/vencoin', icon: CoinIcon, label: 'VenCoin' },
  { to: '/tv', icon: TvIcon, label: 'VentoTV' },
  { to: '/shop', icon: BagIcon, label: "Do'kon" },
  { to: '/settings', icon: GearIcon, label: 'Sozlamalar' },
]

// Floating frosted-glass bottom dock — also catches snowfall (.snow-target)
export default function GlassDock() {
  return (
    <nav className="glass-dock snow-target" aria-label="Asosiy menyu">
      {ITEMS.map(item => (
        <NavLink
          key={item.to}
          to={item.to}
          end={item.end}
          className={({ isActive }) => `dock-item ${isActive ? 'active' : ''}`}
        >
          <span className="dock-icon"><item.icon size={21} /></span>
          <span className="dock-label">{item.label}</span>
        </NavLink>
      ))}
    </nav>
  )
}
