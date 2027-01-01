import { Component } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
import { useState, useEffect, useRef, useCallback } from 'react'
import { usersApi, getInitData } from './api'
import GlassDock from './components/GlassDock'
import Dashboard from './pages/Dashboard'
import Profile from './pages/Profile'
import Subscription from './pages/Subscription'
import Commands from './pages/Commands'
import Stats from './pages/Stats'
import AdminPanel from './pages/AdminPanel'
import Gifts from './pages/Gifts'
import Top from './pages/Top'
import Shop from './pages/Shop'
import Holidays from './pages/Holidays'
import VentoTV from './pages/VentoTV'
import VentoDrop from './pages/VentoDrop'
import VentoCast from './pages/VentoCast'
import VentoEnhance from './pages/VentoEnhance'
import VentoMusic from './pages/VentoMusic'
import Settings from './pages/Settings'
import HomeScreen from './pages/HomeScreen'
import Weather from './pages/Weather'
import Calculator from './pages/Calculator'
import AppScreen from './components/AppScreen'
import LoadingScreen from './components/LoadingScreen'
import LandingPage from './pages/LandingPage'
import LoginSession from './pages/LoginSession'
import AuroraBackground from './components/AuroraBackground'
import SnowCanvas from './components/SnowCanvas'
import DevilGame from './pages/DevilGame'
import { initTheme } from './themes'

initTheme()

export class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }
  static getDerivedStateFromError(error) {
    return { error }
  }
  componentDidCatch(error, info) {
    console.error('Vento Mini App crash:', error, info)
  }
  render() {
    if (this.state.error) {
      return (
        <div style={{
          minHeight: '100vh', display: 'flex', flexDirection: 'column',
          alignItems: 'center', justifyContent: 'center', padding: 24,
          background: '#0b0f1a', color: '#e2e8f0', fontFamily: 'system-ui, sans-serif',
          textAlign: 'center', gap: 12,
        }}>
          <div style={{ fontSize: 40 }}>⚠️</div>
          <div style={{ fontWeight: 700, fontSize: 18 }}>Ilovada xatolik yuz berdi</div>
          <pre style={{
            maxWidth: '100%', overflow: 'auto', textAlign: 'left', fontSize: 12,
            background: 'rgba(239,68,68,0.12)', border: '1px solid rgba(239,68,68,0.4)',
            borderRadius: 12, padding: 12, color: '#fca5a5', whiteSpace: 'pre-wrap',
          }}>
            {String(this.state.error?.message || this.state.error)}
            {'\n\n'}{String(this.state.error?.stack || '').slice(0, 800)}
          </pre>
          <button
            onClick={() => window.location.reload()}
            style={{
              padding: '10px 22px', borderRadius: 12, border: 'none', cursor: 'pointer',
              background: 'linear-gradient(135deg,#6366f1,#8b5cf6)', color: '#fff', fontWeight: 600,
            }}
          >
            🔄 Qayta yuklash
          </button>
        </div>
      )
    }
    return this.props.children
  }
}

// Signal Telegram WebApp immediately (before first paint)
try {
  const tg = window.Telegram?.WebApp
  tg?.ready?.()
  tg?.expand?.()
  tg?.requestFullscreen?.()
  tg?.disableVerticalSwipes?.()
} catch {}

// Inject Telegram safe area as CSS variable
function updateSafeArea() {
  try {
    const tg = window.Telegram?.WebApp || window.parent?.Telegram?.WebApp
    const safeTop = (tg?.safeAreaInset?.top || 0) + (tg?.contentSafeAreaInset?.top || (tg?.isFullscreen ? 44 : 0))
    document.documentElement.style.setProperty('--tg-safe-top', `${safeTop}px`)
  } catch {}
}
updateSafeArea()
try {
  const tg = window.Telegram?.WebApp
  tg?.onEvent?.('safeAreaChanged', updateSafeArea)
  tg?.onEvent?.('contentSafeAreaChanged', updateSafeArea)
} catch {}

function useLoginGuard(loginInProgress) {
  useEffect(() => {
    if (!loginInProgress) return

    const handleBeforeUnload = (e) => {
      const msg = 'Login jarayoni tugallanmagan! Sahifani yopsangiz ma\'lumot saqlanmaydi.'
      e.preventDefault()
      e.returnValue = msg
      return msg
    }

    const tg = window.Telegram?.WebApp
    if (tg?.BackButton) {
      tg.BackButton.show()
      tg.BackButton.onClick(() => {
        tg.showConfirm(
          '⚠️ Login jarayoni tugallanmagan!\n\nSahifani yopsangiz ma\'lumot saqlanmaydi va keyingi safar tozadan boshlashingiz kerak bo\'ladi. Davom etasizmi?',
          (confirmed) => {
            if (confirmed) {
              tg.BackButton.hide()
              localStorage.removeItem('login_in_progress')
              tg.close()
            }
          }
        )
      })
    }

    window.addEventListener('beforeunload', handleBeforeUnload)

    return () => {
      window.removeEventListener('beforeunload', handleBeforeUnload)
      if (tg?.BackButton) {
        tg.BackButton.hide()
        tg.BackButton.offClick()
      }
    }
  }, [loginInProgress])
}


export default function App() {
  const [user, setUser] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [showLogin, setShowLogin] = useState(false)
  const [loginInProgress, setLoginInProgress] = useState(false)
  
  // Check if we should show Devil Game (legacy query param)
  const isDevilMode = new URLSearchParams(window.location.search).get("devil") === "1"

  // Forward Telegram initData to localStorage for sub-iframes
  useEffect(() => {
    const tg = window.Telegram?.WebApp
    if (tg?.initData) {
      localStorage.setItem('tg_init_data', tg.initData)
    }
    // VentoCast deep-link: t.me/<bot>?startapp=cast_<roomCode>
    const sp = tg?.initDataUnsafe?.start_param || ''
    if (sp.startsWith('cast_')) {
      const code = sp.slice(5).replace(/\D/g, '').slice(0, 6)
      if (code.length === 6 && !window.location.pathname.startsWith('/cast')) {
        window.history.pushState({}, '', `/cast/${code}`)
        window.dispatchEvent(new PopStateEvent('popstate'))
      }
    }
  }, [])

  useLoginGuard(loginInProgress)

  const loadUser = useCallback(() => {
    return usersApi.getMe()
      .then(r => {
        if (typeof r.data === 'string' && r.data.includes('<!doctype html>')) {
          throw new Error("Backend tizimiga ulanib bo'lmadi (API URL xatosi)")
        }
        setUser(r.data)
        setError(null)
        return r.data
      })
      .catch(e => {
        const msg = e.response?.data?.detail || e.message || 'Xatolik yuz berdi'
        setError(msg)
        throw e
      })
      .finally(() => setLoading(false))
  }, [])

  const loadedOnceRef = useRef(false)

  useEffect(() => {
    let cancelled = false

    // Telegram Desktop can inject initData a moment after first paint —
    // if it was missing at mount, poll briefly and reload once it appears.
    const needsInitDataPoll = !getInitData()
    let initDataPoll = null

    const load = () => {
      // Only show the full-screen loader on the FIRST load — background
      // refreshes (visibility change, initData poll) must never blank the UI.
      if (!loadedOnceRef.current) setLoading(true)
      usersApi.getMe()
        .then(r => {
          if (cancelled) return
          if (typeof r.data === 'string' && r.data.includes('<!doctype html>')) {
            throw new Error("Backend tizimiga ulanib bo'lmadi (API URL xatosi)")
          }
          setUser(r.data)
          setError(null)
        })
        .catch(e => {
          if (!cancelled) setError(e.response?.data?.detail || e.message || 'Xatolik yuz berdi')
        })
        .finally(() => {
          if (cancelled) return
          loadedOnceRef.current = true
          setLoading(false)
        })
    }

    load()

    if (needsInitDataPoll) {
      let tries = 0
      initDataPoll = setInterval(() => {
        tries += 1
        if (cancelled || tries > 30) {
          clearInterval(initDataPoll)
          return
        }
        if (getInitData()) {
          clearInterval(initDataPoll)
          load()
        }
      }, 500)
    }

    const onVisible = () => {
      if (document.visibilityState === 'visible') load()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      cancelled = true
      if (initDataPoll) clearInterval(initDataPoll)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [])

  const handleStartLogin = () => {
    localStorage.setItem('login_in_progress', '1')
    setLoginInProgress(true)
    setShowLogin(true)
  }

  const handleLoginConnected = () => {
    localStorage.removeItem('login_in_progress')
    setLoginInProgress(false)
    setShowLogin(false)
    setLoading(true)
    loadUser()
  }

  const handleLoginSkip = () => {
    const tg = window.Telegram?.WebApp
    if (loginInProgress && tg) {
      tg.showConfirm(
        '⚠️ Login jarayoni tugallanmagan!\n\nKeyingi safar tozadan boshlashingiz kerak bo\'ladi. Davom etasizmi?',
        (confirmed) => {
          if (confirmed) {
            localStorage.removeItem('login_in_progress')
            setLoginInProgress(false)
            setShowLogin(false)
          }
        }
      )
    } else {
      localStorage.removeItem('login_in_progress')
      setLoginInProgress(false)
      setShowLogin(false)
    }
  }

  if (loading) return <LoadingScreen />

  if (error) {
    const isAuthError = error.includes("X-Init-Data") ||
      error.includes("initData") ||
      error.includes("imzosi") ||
      error.includes("401")
    const hasInitData = !!getInitData()

    // Landing page ONLY for genuine external browsers (no initData at all).
    // Inside Telegram, always render the app — show an error banner instead.
    if (isAuthError && !hasInitData) {
      return <LandingPage />
    }

    if (!(isAuthError && hasInitData)) {
      return (
        <div className="error-screen" style={{ padding: '40px 24px' }}>
          <div className="error-icon">⚠️</div>
          <p style={{ marginBottom: 8 }}>{error}</p>
          <p style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 16 }}>
            Backend serveriga ulanishda muammo yuz berdi.
          </p>
          <button className="btn btn-ghost" style={{ marginTop: 8, width: 'auto', padding: '12px 24px' }}
            onClick={() => window.location.reload()}>
            🔄 Qayta urinish
          </button>
        </div>
      )
    }
    // isAuthError && hasInitData → fall through and render the app with a banner
  }

  if (showLogin) {
    return (
      <div className="app">
        <LoginSession
          user={user}
          onConnected={handleLoginConnected}
          onSkip={handleLoginSkip}
        />
      </div>
    )
  }

  if (isDevilMode) {
    return <DevilGame />
  }

  return (
    <div className="app">
      <AuroraBackground />
      <SnowCanvas />
      {error && getInitData() && (
        <div style={{
          position: 'fixed', top: 10, left: '50%', transform: 'translateX(-50%)',
          zIndex: 500, maxWidth: '90vw',
          background: 'rgba(239,68,68,0.18)', border: '1px solid rgba(239,68,68,0.4)',
          color: '#fca5a5', borderRadius: 12, padding: '10px 16px', fontSize: 13,
          backdropFilter: 'blur(12px)', textAlign: 'center',
        }}>
          ⚠️ {error}
        </div>
      )}
      <Routes>
        <Route path="/" element={<HomeScreen user={user} />} />
        <Route path="/vencoin" element={<AppScreen title="VenCoin"><Dashboard user={user} onStartLogin={handleStartLogin} /></AppScreen>} />
        <Route path="/tv" element={<AppScreen title="VentoTV"><VentoTV /></AppScreen>} />
        <Route path="/drop" element={<AppScreen title="VentoDrop"><VentoDrop /></AppScreen>} />
        <Route path="/cast" element={<VentoCast />} />
        <Route path="/cast/:roomCode" element={<VentoCast />} />
        <Route path="/enhance" element={<AppScreen title="VentoEnhance"><VentoEnhance /></AppScreen>} />
        <Route path="/music" element={<AppScreen title="VentoMusic"><VentoMusic /></AppScreen>} />
        <Route path="/shop" element={<AppScreen title="Do'kon"><Shop /></AppScreen>} />
        <Route path="/devil" element={<DevilGame />} />
        <Route path="/weather" element={<AppScreen title="Ob-havo"><Weather /></AppScreen>} />
        <Route path="/calculator" element={<AppScreen title="Kalkulyator"><Calculator /></AppScreen>} />
        <Route path="/settings" element={<AppScreen title="Sozlamalar"><Settings /></AppScreen>} />
        <Route path="/profile" element={
          <Profile
            user={user}
            onStartLogin={handleStartLogin}
          />
        } />
        <Route path="/subscription" element={<Subscription user={user} />} />
        <Route path="/commands" element={<Commands user={user} />} />
        <Route path="/stats" element={<Stats user={user} />} />
        <Route path="/gifts" element={<Gifts />} />
        <Route path="/top" element={<Top />} />
        <Route path="/holidays" element={<Holidays />} />
        {user?.is_admin && (
          <Route path="/admin" element={<AdminPanel user={user} />} />
        )}
        <Route path="/login" element={
          <LoginSession
            user={user}
            onConnected={handleLoginConnected}
            onSkip={handleLoginSkip}
          />
        } />
        <Route path="*" element={<Navigate to="/" />} />
      </Routes>
      <GlassDock />
    </div>
  )
}
