import { NavLink } from 'react-router-dom'
import { HomeIcon, GiftIcon, TrophyIcon, CalendarIcon, UserIcon, TvIcon } from './icons'

const ITEMS = [
  { to: '/', icon: HomeIcon, label: 'Asosiy', end: true },
  { to: '/tv', icon: TvIcon, label: 'VentoTV' },
  { to: '/gifts', icon: GiftIcon, label: "Sovg'alar" },
  { to: '/top', icon: TrophyIcon, label: 'TOP' },
  { to: '/holidays', icon: CalendarIcon, label: 'Bayramlar' },
  { to: '/profile', icon: UserIcon, label: 'Profil' },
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
