// iOS 27 "Liquid Glass" style multi-layer gradient SVG icons

const S = ({ children, size = 24, ...props }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" {...props}>
    {children}
  </svg>
)

export function CoinIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="vc-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#fde68a" />
          <stop offset="0.5" stopColor="#f59e0b" />
          <stop offset="1" stopColor="#d97706" />
        </linearGradient>
        <linearGradient id="vc-sh" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#fff7ed" stopOpacity="0.9" />
          <stop offset="1" stopColor="#fff7ed" stopOpacity="0" />
        </linearGradient>
      </defs>
      <circle cx="12" cy="12" r="10" fill="url(#vc-g)" />
      <circle cx="12" cy="12" r="10" fill="url(#vc-sh)" opacity="0.35" />
      <circle cx="12" cy="12" r="7.2" fill="none" stroke="#fff" strokeOpacity="0.55" strokeWidth="1" />
      <path d="M12 7.5l1.1 2.4 2.6.3-1.9 1.8.5 2.6-2.3-1.3-2.3 1.3.5-2.6-1.9-1.8 2.6-.3z" fill="#fff" opacity="0.95" />
      <ellipse cx="9.5" cy="8" rx="3" ry="1.6" fill="#fff" opacity="0.5" transform="rotate(-25 9.5 8)" />
    </S>
  )
}

export function FlameIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="fl-g" x1="0" y1="1" x2="0" y2="0">
          <stop offset="0" stopColor="#ef4444" />
          <stop offset="0.55" stopColor="#f97316" />
          <stop offset="1" stopColor="#fbbf24" />
        </linearGradient>
      </defs>
      <path d="M12 2c1 3-3 4.5-3 8a3 3 0 006 .5C16.5 9 18 10 18 12.5A6 6 0 016 12.5C6 8 10 6.5 12 2z" fill="url(#fl-g)" />
      <path d="M12 9c.6 1.6-1.6 2.6-1.6 4.4a1.6 1.6 0 003.2.2c.8-1.2 1.4-2 1.4-3.1A3.2 3.2 0 0012 9z" fill="#fde68a" opacity="0.9" />
      <path d="M8.5 14.5c.8 2.6 2.4 4 3.5 4s2.7-1.4 3.5-4" stroke="#f97316" strokeWidth="1.4" strokeLinecap="round" fill="none" opacity="0.7" />
    </S>
  )
}

export function FreezeIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="fz-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#bae6fd" />
          <stop offset="0.5" stopColor="#38bdf8" />
          <stop offset="1" stopColor="#6366f1" />
        </linearGradient>
      </defs>
      <g stroke="url(#fz-g)" strokeWidth="1.8" strokeLinecap="round">
        <path d="M12 3v18M4.2 7.5l15.6 9M19.8 7.5l-15.6 9" />
        <path d="M12 3l-2 2.2M12 3l2 2.2M12 21l-2-2.2M12 21l2-2.2M4.2 7.5L6 9.5M4.2 7.5L5.4 5.6M19.8 16.5l-1.8-2M19.8 16.5l1.4 1.9M19.8 7.5l-1.8 2M19.8 7.5l1.4-1.9M4.2 16.5l1.8-2M4.2 16.5L3 18.4" strokeWidth="1.3" />
      </g>
      <circle cx="12" cy="12" r="2.2" fill="#e0f2fe" opacity="0.95" />
    </S>
  )
}

export function GiftIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="gf-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#f472b6" />
          <stop offset="1" stopColor="#a855f7" />
        </linearGradient>
      </defs>
      <rect x="4" y="10" width="16" height="10" rx="2" fill="url(#gf-g)" />
      <rect x="3" y="7.5" width="18" height="3.4" rx="1.4" fill="#f9a8d4" />
      <path d="M12 7.5V20" stroke="#fbcfe8" strokeWidth="1.4" />
      <path d="M12 7.5c-2.8 0-4.8-1.6-4.8-3.6C7.2 2.4 9 1.6 10.4 2.6c1 .7 1.6 2 1.6 4.9zm0 0c2.8 0 4.8-1.6 4.8-3.6 0-1.5-1.8-2.3-3.2-1.3-.8.6-1.6 2-1.6 4.9z" fill="#f472b6" />
      <ellipse cx="8.5" cy="4" rx="2.4" ry="1.2" fill="#fff" opacity="0.4" transform="rotate(-20 8.5 4)" />
    </S>
  )
}

export function CalendarIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="cal-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#67e8f9" />
          <stop offset="1" stopColor="#3b82f6" />
        </linearGradient>
      </defs>
      <rect x="4" y="5.5" width="16" height="14.5" rx="3" fill="url(#cal-g)" />
      <rect x="4" y="5.5" width="16" height="5" rx="2.5" fill="#0ea5e9" opacity="0.85" />
      <path d="M4 8.5h16" stroke="#e0f2fe" strokeWidth="0.8" opacity="0.6" />
      <rect x="8" y="3" width="1.8" height="4" rx="0.9" fill="#bae6fd" />
      <rect x="14.2" y="3" width="1.8" height="4" rx="0.9" fill="#bae6fd" />
      <path d="M12 11.5l.9 1.8 2 .3-1.5 1.4.4 2-1.8-1-1.8 1 .4-2-1.5-1.4 2-.3z" fill="#fff" />
    </S>
  )
}

export function ShieldIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="sh-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#6ee7b7" />
          <stop offset="1" stopColor="#059669" />
        </linearGradient>
      </defs>
      <path d="M12 2.8l7.5 3v5.7c0 4.6-3.2 8-7.5 9.7-4.3-1.7-7.5-5.1-7.5-9.7V5.8z" fill="url(#sh-g)" />
      <path d="M12 2.8l7.5 3v5.7c0 4.6-3.2 8-7.5 9.7-4.3-1.7-7.5-5.1-7.5-9.7V5.8z" fill="#fff" opacity="0.12" />
      <path d="M8.8 11.8l2.2 2.2 4.2-4.4" stroke="#fff" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" fill="none" />
    </S>
  )
}

export function LinkIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="ln-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#c4b5fd" />
          <stop offset="1" stopColor="#7c3aed" />
        </linearGradient>
      </defs>
      <path d="M10 14.5a4.5 4.5 0 006.4.4l2.6-2.6a4.5 4.5 0 00-6.4-6.4l-1.2 1.2" stroke="url(#ln-g)" strokeWidth="2" strokeLinecap="round" fill="none" />
      <path d="M14 9.5a4.5 4.5 0 00-6.4-.4l-2.6 2.6a4.5 4.5 0 006.4 6.4l1.2-1.2" stroke="url(#ln-g)" strokeWidth="2" strokeLinecap="round" fill="none" />
      <circle cx="12" cy="12" r="1.6" fill="#ede9fe" />
    </S>
  )
}

export function CrownIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="cw-g" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#fde047" />
          <stop offset="1" stopColor="#d97706" />
        </linearGradient>
      </defs>
      <path d="M4 17.5l-1.2-8.5L8 12l4-6.5L16 12l5.2-3.5L20 17.5z" fill="url(#cw-g)" />
      <rect x="4.5" y="18.5" width="15" height="2" rx="1" fill="#f59e0b" />
      <circle cx="12" cy="9.5" r="1.4" fill="#ef4444" />
      <circle cx="8" cy="11" r="1" fill="#3b82f6" />
      <circle cx="16" cy="11" r="1" fill="#22c55e" />
      <ellipse cx="9" cy="6.5" rx="2" ry="1" fill="#fff" opacity="0.45" transform="rotate(-15 9 6.5)" />
    </S>
  )
}

export function SnowIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <g stroke="#e0f2fe" strokeWidth="1.7" strokeLinecap="round">
        <path d="M12 3v18M4.5 7.5l15 9M19.5 7.5l-15 9" />
        <path d="M12 3l-1.8 1.8M12 3l1.8 1.8M12 21l-1.8-1.8M12 21l1.8-1.8M4.5 7.5L6 9.3M4.5 7.5L3.2 6M19.5 16.5l-1.5-1.8M19.5 16.5l1.3 1.5M19.5 7.5l-1.5 1.8M19.5 7.5l1.3-1.5M4.5 16.5l1.5-1.8M4.5 16.5L3.2 18" strokeWidth="1.1" />
      </g>
    </S>
  )
}

export function CheckIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="ck-g" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#6ee7b7" />
          <stop offset="1" stopColor="#059669" />
        </linearGradient>
      </defs>
      <circle cx="12" cy="12" r="10" fill="url(#ck-g)" />
      <circle cx="12" cy="12" r="10" fill="#fff" opacity="0.14" />
      <path d="M7.2 12.4l3.1 3.1 6.5-6.8" stroke="#fff" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" fill="none" />
    </S>
  )
}

export function CloseIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="x-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#fda4af" />
          <stop offset="1" stopColor="#e11d48" />
        </linearGradient>
      </defs>
      <circle cx="12" cy="12" r="10" fill="url(#x-g)" />
      <circle cx="12" cy="12" r="10" fill="#fff" opacity="0.14" />
      <path d="M8.5 8.5l7 7M15.5 8.5l-7 7" stroke="#fff" strokeWidth="2" strokeLinecap="round" />
    </S>
  )
}

export function HomeIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="hm-g" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#bae6fd" />
          <stop offset="1" stopColor="#0284c7" />
        </linearGradient>
      </defs>
      <path d="M4 11.2L12 4.5l8 6.7v8.3a1.5 1.5 0 01-1.5 1.5h-13A1.5 1.5 0 014 19.5z" fill="url(#hm-g)" />
      <path d="M4 11.2L12 4.5l8 6.7v8.3a1.5 1.5 0 01-1.5 1.5h-13A1.5 1.5 0 014 19.5z" fill="#fff" opacity="0.15" />
      <rect x="10" y="14" width="4" height="7" rx="1" fill="#0c4a6e" opacity="0.55" />
      <ellipse cx="9" cy="8" rx="2.6" ry="1.3" fill="#fff" opacity="0.45" transform="rotate(-20 9 8)" />
    </S>
  )
}

export function UserIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="us-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#c4b5fd" />
          <stop offset="1" stopColor="#7c3aed" />
        </linearGradient>
      </defs>
      <circle cx="12" cy="8.2" r="3.8" fill="url(#us-g)" />
      <path d="M4.8 20c1.4-3.6 4-5.4 7.2-5.4s5.8 1.8 7.2 5.4a1 1 0 01-.9 1.5H5.7a1 1 0 01-.9-1.5z" fill="url(#us-g)" />
      <circle cx="12" cy="8.2" r="3.8" fill="#fff" opacity="0.14" />
      <ellipse cx="10.5" cy="6.8" rx="1.6" ry="0.9" fill="#fff" opacity="0.5" transform="rotate(-25 10.5 6.8)" />
    </S>
  )
}

export function TrophyIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="tr-g" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#fde68a" />
          <stop offset="1" stopColor="#d97706" />
        </linearGradient>
      </defs>
      <path d="M7 4h10v5a5 5 0 01-10 0z" fill="url(#tr-g)" />
      <path d="M7 5H4.5a2.5 2.5 0 002.4 3.4M17 5h2.5a2.5 2.5 0 01-2.4 3.4" stroke="url(#tr-g)" strokeWidth="1.6" strokeLinecap="round" fill="none" />
      <path d="M12 14v3M8.5 20h7M10 17h4l.8 3H9.2z" fill="url(#tr-g)" />
      <path d="M7 4h10v5a5 5 0 01-10 0z" fill="#fff" opacity="0.16" />
      <ellipse cx="9.5" cy="6" rx="2" ry="1" fill="#fff" opacity="0.45" transform="rotate(-15 9.5 6)" />
    </S>
  )
}

export function ChartIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="ch-g" x1="0" y1="1" x2="0" y2="0">
          <stop offset="0" stopColor="#34d399" />
          <stop offset="1" stopColor="#0ea5e9" />
        </linearGradient>
      </defs>
      <rect x="4" y="12" width="3.4" height="8" rx="1.2" fill="url(#ch-g)" />
      <rect x="10.3" y="8" width="3.4" height="12" rx="1.2" fill="url(#ch-g)" />
      <rect x="16.6" y="4.5" width="3.4" height="15.5" rx="1.2" fill="url(#ch-g)" />
      <path d="M4 12l6.3-4 6.3 3.5L20 4" stroke="#7dd3fc" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" fill="none" />
      <circle cx="20" cy="4" r="1.6" fill="#e0f2fe" />
    </S>
  )
}

export function StarIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="st-g" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#fde047" />
          <stop offset="1" stopColor="#f59e0b" />
        </linearGradient>
      </defs>
      <path d="M12 3.6l2.5 5.2 5.7.8-4.1 4 1 5.7-5.1-2.7-5.1 2.7 1-5.7-4.1-4 5.7-.8z" fill="url(#st-g)" />
      <path d="M12 3.6l2.5 5.2 5.7.8-4.1 4 1 5.7-5.1-2.7-5.1 2.7 1-5.7-4.1-4 5.7-.8z" fill="#fff" opacity="0.16" />
      <ellipse cx="10" cy="7" rx="2.2" ry="1.1" fill="#fff" opacity="0.5" transform="rotate(-18 10 7)" />
    </S>
  )
}

export function BagIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="bg-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#f9a8d4" />
          <stop offset="1" stopColor="#db2777" />
        </linearGradient>
      </defs>
      <path d="M5.5 8h13l-1 12a2 2 0 01-2 1.8h-7a2 2 0 01-2-1.8z" fill="url(#bg-g)" />
      <path d="M9 8V6.5a3 3 0 016 0V8" stroke="url(#bg-g)" strokeWidth="1.8" strokeLinecap="round" fill="none" />
      <path d="M5.5 8h13l-1 12a2 2 0 01-2 1.8h-7a2 2 0 01-2-1.8z" fill="#fff" opacity="0.14" />
      <ellipse cx="9.5" cy="12" rx="2" ry="1.1" fill="#fff" opacity="0.35" transform="rotate(-20 9.5 12)" />
    </S>
  )
}

export function KeyboardIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="kb-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#93c5fd" />
          <stop offset="1" stopColor="#2563eb" />
        </linearGradient>
      </defs>
      <rect x="3" y="6.5" width="18" height="12" rx="2.5" fill="url(#kb-g)" />
      <rect x="3" y="6.5" width="18" height="12" rx="2.5" fill="#fff" opacity="0.14" />
      <g fill="#0b1e3f" opacity="0.75">
        <rect x="6" y="9.5" width="2" height="2" rx="0.5" /><rect x="10" y="9.5" width="2" height="2" rx="0.5" /><rect x="14" y="9.5" width="2" height="2" rx="0.5" /><rect x="18" y="9.5" width="2" height="2" rx="0.5" />
        <rect x="8" y="13.5" width="8" height="2" rx="1" />
      </g>
    </S>
  )
}

export function WrenchIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="wr-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#cbd5e1" />
          <stop offset="1" stopColor="#475569" />
        </linearGradient>
      </defs>
      <path d="M14.5 6.5a4 4 0 00-5.3 5.3L4 17l3 3 5.2-5.2a4 4 0 005.3-5.3l-2.6 2.6-2.4-.6-.6-2.4z" fill="url(#wr-g)" />
      <path d="M14.5 6.5a4 4 0 00-5.3 5.3L4 17l3 3 5.2-5.2a4 4 0 005.3-5.3l-2.6 2.6-2.4-.6-.6-2.4z" fill="#fff" opacity="0.16" />
    </S>
  )
}

export function PaletteIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="pl-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#f0abfc" />
          <stop offset="1" stopColor="#9333ea" />
        </linearGradient>
      </defs>
      <path d="M12 3a9 9 0 100 18c1.5 0 2-1 2-2 0-.6-.4-1-.4-1.5 0-.8.7-1.5 1.5-1.5H17a4 4 0 004-4c0-4.4-4-9-9-9z" fill="url(#pl-g)" />
      <circle cx="7.8" cy="10.5" r="1.2" fill="#f472b6" /><circle cx="12" cy="7.8" r="1.2" fill="#fbbf24" />
      <circle cx="16.2" cy="10.5" r="1.2" fill="#34d399" /><circle cx="9.5" cy="15" r="1.2" fill="#60a5fa" />
      <path d="M12 3a9 9 0 100 18c1.5 0 2-1 2-2 0-.6-.4-1-.4-1.5 0-.8.7-1.5 1.5-1.5H17a4 4 0 004-4c0-4.4-4-9-9-9z" fill="#fff" opacity="0.12" />
    </S>
  )
}

export function TvIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="tv-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#fda4af" />
          <stop offset="0.5" stopColor="#e11d48" />
          <stop offset="1" stopColor="#7c3aed" />
        </linearGradient>
      </defs>
      <rect x="3" y="6" width="18" height="13" rx="3" fill="url(#tv-g)" />
      <rect x="3" y="6" width="18" height="13" rx="3" fill="#fff" opacity="0.14" />
      <rect x="8" y="21" width="8" height="1.6" rx="0.8" fill="#94a3b8" />
      <rect x="10.5" y="22.6" width="3" height="1.2" rx="0.6" fill="#64748b" />
      <circle cx="8" cy="10.5" r="1.4" fill="#fecdd3" opacity="0.9" />
      <path d="M12 9.5l3.5 2-3.5 2z" fill="#fff" opacity="0.95" />
    </S>
  )
}

export function GearIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="gr-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#e2e8f0" />
          <stop offset="1" stopColor="#94a3b8" />
        </linearGradient>
      </defs>
      <circle cx="12" cy="12" r="3.2" fill="url(#gr-g)" />
      <path d="M12 2.5l1.2 2.6 2.8-.6 1 2.7 2.7 1-.6 2.8 2.6 1.2-2.6 1.2.6 2.8-2.7 1-1 2.7-2.8-.6L12 21.5l-1.2-2.6-2.8.6-1-2.7-2.7-1 .6-2.8L2.3 12l2.6-1.2-.6-2.8 2.7-1 1-2.7 2.8.6z" fill="none" stroke="url(#gr-g)" strokeWidth="1.6" strokeLinejoin="round" />
    </S>
  )
}

export function CakeIcon({ size = 24, ...p }) {
  return (
    <S size={size} {...p}>
      <defs>
        <linearGradient id="bk-g" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#fda4af" />
          <stop offset="1" stopColor="#e11d48" />
        </linearGradient>
      </defs>
      <rect x="4" y="11" width="16" height="9" rx="2" fill="url(#bk-g)" />
      <rect x="4" y="14.5" width="16" height="2" fill="#fff" opacity="0.5" />
      <rect x="9" y="7" width="6" height="4" rx="1" fill="#fff" opacity="0.85" />
      <path d="M12 7V4.5" stroke="#94a3b8" strokeWidth="1.2" strokeLinecap="round" />
      <circle cx="12" cy="3.8" r="1" fill="#fbbf24" />
      <path d="M4 11l16 0" stroke="#fff" strokeWidth="0.8" opacity="0.4" />
      <ellipse cx="9" cy="13.5" rx="2" ry="1" fill="#fff" opacity="0.3" transform="rotate(-15 9 13.5)" />
    </S>
  )
}
