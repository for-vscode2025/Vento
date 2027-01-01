import { useState, useEffect, useRef, useCallback } from 'react'
import { useParams, useNavigate, useLocation } from 'react-router-dom'
import Hls from 'hls.js'
import { castApi, ventotvApi, getInitData, API_BASE } from '../api'

const REACTIONS = ['🔥', '⚽️', '😂', '❤️', '👏']

const glass = {
  background: 'rgba(255,255,255,0.08)',
  backdropFilter: 'blur(24px) saturate(160%)',
  WebkitBackdropFilter: 'blur(24px) saturate(160%)',
  border: '1px solid rgba(255,255,255,0.14)',
  borderRadius: '24px',
  boxShadow: '0 8px 32px rgba(0,0,0,0.25)',
}

function streamSrc(path) {
  const base = (API_BASE || '/api').replace(/\/api\/?$/, '')
  return `${base}${path}`
}

function resolveStream(ch) {
  if (!ch) return ''
  const raw = ch.stream_url || ch.direct_url || ''
  if (!raw) return ''
  if (raw.startsWith('http')) return raw
  return streamSrc(raw)
}

export default function VentoCast() {
  const { roomCode: paramCode } = useParams()
  const navigate = useNavigate()
  const location = useLocation()

  const [joinCode, setJoinCode] = useState('')
  const [rooms, setRooms] = useState([])
  const [channels, setChannels] = useState([])
  const [selectedCh, setSelectedCh] = useState(null)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState(null)

  // room state
  const [room, setRoom] = useState(null)
  const [isHost, setIsHost] = useState(false)
  const [viewers, setViewers] = useState(0)
  const [messages, setMessages] = useState([])
  const [chatText, setChatText] = useState('')
  const [floaters, setFloaters] = useState([])

  const videoRef = useRef(null)
  const hlsRef = useRef(null)
  const wsRef = useRef(null)
  const chatEndRef = useRef(null)
  const lastSentRef = useRef(0)
  const roomRef = useRef(null)

  roomRef.current = room

  // ---------- join / create screen ----------
  useEffect(() => {
    if (paramCode) return
    castApi.rooms().then(r => setRooms(r.data?.rooms || [])).catch(() => {})
    ventotvApi.channels().then(r => {
      const chs = r.data?.channels || r.data || []
      setChannels(Array.isArray(chs) ? chs : [])
    }).catch(() => {})
    // preselect channel passed from VentoTV
    const st = location.state?.channel
    if (st) setSelectedCh(st)
  }, [paramCode])

  const doCreate = useCallback(async () => {
    if (!selectedCh) { setError('Kanal tanlang'); return }
    setCreating(true)
    setError(null)
    try {
      const stream_url = selectedCh.stream_url || selectedCh.direct_url || ''
      const { data } = await castApi.create({
        title: selectedCh.name || 'VentoCast',
        stream_url,
        channel_name: selectedCh.name || 'VentoTV',
        channel_id: selectedCh.id,
      })
      navigate(`/cast/${data.room_code}`, { replace: true })
    } catch (e) {
      setError(e?.response?.data?.detail || 'Xona yaratib bo\'lmadi')
    } finally {
      setCreating(false)
    }
  }, [selectedCh, navigate])

  const doJoin = useCallback(() => {
    const code = joinCode.replace(/\D/g, '').slice(0, 6)
    if (code.length !== 6) { setError('6 xonali kod kiriting'); return }
    navigate(`/cast/${code}`)
  }, [joinCode, navigate])

  // ---------- room lifecycle ----------
  useEffect(() => {
    if (!paramCode) return
    let cancelled = false

    async function boot() {
      try {
        const { data } = await castApi.state(paramCode)
        if (cancelled) return
        setRoom(data)
        setIsHost(!!data.is_host)
        setViewers(data.viewers || 0)
        setMessages(data.messages || [])
      } catch (e) {
        if (!cancelled) setError(e?.response?.data?.detail || 'Xona topilmadi')
        return
      }
      connectWs()
    }

    function connectWs() {
      const initData = getInitData()
      if (!initData) { setError('Telegram initData yo\'q'); return }
      const base = (API_BASE || '/api').replace(/\/api\/?$/, '')
      const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
      const wsUrl = `${proto}://${window.location.host}${base}/api/cast/ws/${paramCode}?initData=${encodeURIComponent(initData)}`
      const ws = new WebSocket(wsUrl)
      wsRef.current = ws

      ws.onmessage = (ev) => {
        let msg
        try { msg = JSON.parse(ev.data) } catch { return }
        handleWs(msg)
      }
      ws.onclose = (ev) => {
        if (ev.code === 4003) setError('Siz bu xonadan chiqarib yuborildingiz')
        else if (ev.code === 4004) setError('Xona topilmadi')
        else if (ev.code === 1000) setError('Xona yopildi')
      }
    }

    function handleWs(msg) {
      switch (msg.type) {
        case 'state':
          setRoom(prev => ({ ...(prev || {}), ...msg }))
          setIsHost(!!msg.is_host)
          setViewers(msg.viewers || 0)
          if (msg.messages) setMessages(msg.messages)
          break
        case 'presence':
          setViewers(msg.viewers ?? viewers)
          setMessages(prev => [...prev, {
            type: 'system', user_id: msg.user_id, name: msg.name,
            text: msg.event === 'join' ? '👋 qo\'shildi' : msg.event === 'leave' ? '👋 chiqdi' : '🚫 haydaldi',
            timestamp: Date.now() / 1000,
          }].slice(-50))
          break
        case 'chat':
          setMessages(prev => [...prev, msg].slice(-50))
          break
        case 'reaction':
          addFloater(msg.emoji, msg.name)
          break
        case 'sync':
          applySync(msg)
          break
        case 'end':
          setError('Xona egasi yopdi')
          break
      }
    }

    function applySync(msg) {
      setRoom(prev => prev ? { ...prev, ...msg } : prev)
      if (msg.action === 'channel' && msg.stream_url) {
        const ch = { stream_url: msg.stream_url, name: msg.channel_name, is_hls: true }
        startPlayback(ch)
      } else if (msg.action === 'play' || msg.action === 'pause') {
        const v = videoRef.current
        if (v) { msg.action === 'play' ? v.play().catch(() => {}) : v.pause() }
      } else if (msg.action === 'seek') {
        const v = videoRef.current
        if (v && msg.playback_time) { try { v.currentTime = msg.playback_time } catch {} }
      }
    }

    boot()
    return () => {
      cancelled = true
      if (wsRef.current) { try { wsRef.current.close() } catch {} wsRef.current = null }
      if (hlsRef.current) { try { hlsRef.current.destroy() } catch {} hlsRef.current = null }
      clearStallTimer()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paramCode])

  // ---------- player (silent multi-source failover) ----------
  const urlIdxRef = useRef(0)
  const candidatesRef = useRef([])
  const stallTimerRef = useRef(null)
  const lastTimeRef = useRef(0)
  const PROMO_RE = /promo|limit|stub|banner|cinerama\.uz\/tv/i

  const clearStallTimer = useCallback(() => {
    if (stallTimerRef.current) { clearInterval(stallTimerRef.current); stallTimerRef.current = null }
  }, [])

  const getCandidates = useCallback((ch) => {
    const cands = []
    const urls = ch.stream_urls || []
    urls.forEach(u => { if (u && u.startsWith('http') && !cands.includes(u)) cands.push(u) })
    if (ch.id != null) {
      urls.forEach((_, i) => {
        const relay = streamSrc(`/api/ventotv/stream/${ch.id}.m3u8?u=${i}`)
        if (!cands.includes(relay)) cands.push(relay)
      })
    }
    const raw = resolveStream(ch)
    if (raw && !cands.includes(raw)) cands.push(raw)
    return cands
  }, [])

  const startPlayback = useCallback((ch) => {
    const video = videoRef.current
    if (!video) return
    if (hlsRef.current) { try { hlsRef.current.destroy() } catch {} hlsRef.current = null }
    clearStallTimer()
    const cands = getCandidates(ch)
    candidatesRef.current = cands
    const idx = Math.min(urlIdxRef.current, Math.max(cands.length - 1, 0))
    const src = cands[idx] || ''
    if (!src) return
    const switchToNext = () => {
      urlIdxRef.current += 1
      if (urlIdxRef.current >= cands.length) return false
      startPlayback(ch)
      return true
    }
    if (src.includes('.m3u8') && Hls.isSupported()) {
      const hls = new Hls({ enableWorker: true, lowLatencyMode: true, maxBufferLength: 30 })
      hlsRef.current = hls
      hls.loadSource(src)
      hls.attachMedia(video)
      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        video.play().catch(() => {})
        lastTimeRef.current = -1
        stallTimerRef.current = setInterval(() => {
          const v = videoRef.current
          if (!v || v.paused || v.ended || v.readyState < 3) return
          if (v.currentTime === lastTimeRef.current) switchToNext()
          else lastTimeRef.current = v.currentTime
        }, 4000)
      })
      hls.on(Hls.Events.FRAG_LOADED, (_e, data) => {
        if (PROMO_RE.test(data?.frag?.url || '')) switchToNext()
      })
      hls.on(Hls.Events.LEVEL_LOADED, (_e, data) => {
        const u = data?.url || data?.details?.url || ''
        if (PROMO_RE.test(u) || data?.details?.playlistType === 'VOD') switchToNext()
      })
      hls.on(Hls.Events.ERROR, (_e, data) => {
        if (!data.fatal) return
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR) { switchToNext(); return }
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR) { try { hls.recoverMediaError() } catch {} }
      })
    } else {
      video.src = src
      video.play().catch(() => {})
    }
  }, [getCandidates, clearStallTimer])

  useEffect(() => {
    if (room?.stream_url && videoRef.current) {
      urlIdxRef.current = 0
      candidatesRef.current = []
      startPlayback({ stream_url: room.stream_url, is_hls: true })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [room?.stream_url])

  // ---------- chat ----------
  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  const sendChat = useCallback(() => {
    const text = chatText.trim()
    if (!text || !wsRef.current || wsRef.current.readyState !== 1) return
    const now = Date.now() / 1000
    if (now - lastSentRef.current < 1) return
    lastSentRef.current = now
    wsRef.current.send(JSON.stringify({ type: 'chat', text: text.slice(0, 300) }))
    setChatText('')
  }, [chatText])

  const sendReaction = useCallback((emoji) => {
    if (wsRef.current && wsRef.current.readyState === 1) {
      wsRef.current.send(JSON.stringify({ type: 'reaction', emoji }))
    }
  }, [])

  const addFloater = useCallback((emoji, name) => {
    const id = Date.now() + Math.random()
    setFloaters(prev => [...prev, { id, emoji, name }])
    setTimeout(() => setFloaters(prev => prev.filter(f => f.id !== id)), 3000)
  }, [])

  const sendSync = useCallback((payload) => {
    if (wsRef.current && wsRef.current.readyState === 1) {
      wsRef.current.send(JSON.stringify({ type: 'sync', ...payload }))
    }
  }, [])

  const kickUser = useCallback((userId) => {
    if (wsRef.current && wsRef.current.readyState === 1) {
      wsRef.current.send(JSON.stringify({ type: 'kick', user_id: userId }))
    }
  }, [])

  const endRoom = useCallback(async () => {
    try { await castApi.end(paramCode) } catch {}
    if (wsRef.current) { try { wsRef.current.send(JSON.stringify({ type: 'end' })) } catch {} }
    navigate('/cast')
  }, [paramCode, navigate])

  const shareRoom = useCallback(() => {
    const tg = window.Telegram?.WebApp
    const url = `https://t.me/${tg?.initDataUnsafe?.username ? '' : ''}` // placeholder
    const link = `${window.location.origin}/cast/${paramCode}`
    if (tg?.openTelegramLink) {
      tg.openTelegramLink(`https://t.me/share/url?url=${encodeURIComponent(link)}&text=${encodeURIComponent('🎬 VentoCast: ' + (room?.title || 'Watch Party'))}`)
    } else {
      navigator.clipboard?.writeText(link)
    }
  }, [paramCode, room])

  const copyCode = useCallback(() => {
    navigator.clipboard?.writeText(paramCode || '')
  }, [paramCode])

  // ---------- render: join/create ----------
  if (!paramCode) {
    return (
      <div style={{ padding: '16px', maxWidth: '520px', margin: '0 auto' }}>
        <div style={{ ...glass, padding: '24px 20px', marginTop: '12px' }}>
          <div style={{ fontSize: '40px', textAlign: 'center', marginBottom: '8px' }}>🎬</div>
          <div style={{ textAlign: 'center', color: 'rgba(255,255,255,0.75)', fontSize: '14px', marginBottom: '20px' }}>
            VentoCast — sinxron Watch Party
          </div>

          <label style={{ color: 'rgba(255,255,255,0.8)', fontSize: '13px', display: 'block', marginBottom: '6px' }}>
            Xonaga qo'shilish (6 xonali kod)
          </label>
          <input
            style={{ width: '100%', padding: '14px 16px', fontSize: '20px', letterSpacing: '0.35em', textAlign: 'center', color: '#fff', background: 'rgba(255,255,255,0.06)', border: '1px solid rgba(255,255,255,0.16)', borderRadius: '16px', outline: 'none', boxSizing: 'border-box' }}
            inputMode="numeric" maxLength={6} placeholder="••••••"
            value={joinCode} onChange={e => setJoinCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
          />
          <button onClick={doJoin} style={{ width: '100%', marginTop: '12px', padding: '14px', borderRadius: '16px', border: 'none', background: 'rgba(255,255,255,0.12)', color: '#fff', fontSize: '15px', fontWeight: 600, cursor: 'pointer' }}>
            🔗 Xonaga kirish
          </button>

          <div style={{ textAlign: 'center', color: 'rgba(255,255,255,0.4)', fontSize: '12px', margin: '18px 0' }}>— yoki —</div>

          <label style={{ color: 'rgba(255,255,255,0.8)', fontSize: '13px', display: 'block', marginBottom: '6px' }}>
            Yangi xona yaratish (VentoTV kanali)
          </label>
          <select
            value={selectedCh?.id || ''}
            onChange={e => setSelectedCh(channels.find(c => String(c.id) === e.target.value) || null)}
            style={{ width: '100%', padding: '12px 14px', fontSize: '14px', color: '#fff', background: 'rgba(255,255,255,0.06)', border: '1px solid rgba(255,255,255,0.16)', borderRadius: '16px', outline: 'none' }}
          >
            <option value="" style={{ background: '#1a1a2e' }}>Kanal tanlang...</option>
            {channels.map(c => (
              <option key={c.id} value={c.id} style={{ background: '#1a1a2e' }}>{c.logo_emoji || '📺'} {c.name}</option>
            ))}
          </select>
          <button onClick={doCreate} disabled={creating || !selectedCh} style={{ width: '100%', marginTop: '12px', padding: '14px', borderRadius: '16px', border: 'none', background: 'linear-gradient(135deg, #6a5cff, #9b6bff)', color: '#fff', fontSize: '15px', fontWeight: 700, cursor: 'pointer', boxShadow: '0 6px 20px rgba(106,92,255,0.4)', opacity: (creating || !selectedCh) ? 0.6 : 1 }}>
            {creating ? '⏳ Yaratilmoqda...' : '🎬 Watch Party yaratish'}
          </button>

          {rooms.length > 0 && (
            <div style={{ marginTop: '20px' }}>
              <div style={{ color: 'rgba(255,255,255,0.6)', fontSize: '13px', marginBottom: '8px' }}>Faol xonalar:</div>
              {rooms.map(r => (
                <div key={r.room_code} onClick={() => navigate(`/cast/${r.room_code}`)} style={{ ...glass, padding: '12px 14px', marginBottom: '8px', cursor: 'pointer', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <div>
                    <div style={{ color: '#fff', fontSize: '14px', fontWeight: 600 }}>{r.title}</div>
                    <div style={{ color: 'rgba(255,255,255,0.5)', fontSize: '12px' }}>{r.channel_name}</div>
                  </div>
                  <div style={{ color: 'rgba(255,255,255,0.7)', fontSize: '13px' }}>👁 {r.viewers} · {r.room_code}</div>
                </div>
              ))}
            </div>
          )}

          {error && <div style={{ marginTop: '14px', padding: '10px 14px', borderRadius: '12px', background: 'rgba(255,80,80,0.15)', border: '1px solid rgba(255,80,80,0.3)', color: '#ffb4b4', fontSize: '14px' }}>{error}</div>}
        </div>
      </div>
    )
  }

  // ---------- render: room ----------
  const hostChannels = channels

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100vh', background: '#0b0b14' }}>
      {/* Top sticky player — 40% */}
      <div style={{ height: '40%', position: 'relative', background: '#000', flexShrink: 0 }}>
        <video ref={videoRef} autoPlay playsInline style={{ width: '100%', height: '100%', objectFit: 'contain' }} />
        {/* floating reactions */}
        <div style={{ position: 'absolute', top: 8, right: 8, display: 'flex', gap: 6 }}>
          <span style={{ ...glass, padding: '4px 10px', fontSize: '13px', color: '#fff' }}>👁 {viewers}</span>
          <button onClick={copyCode} style={{ ...glass, padding: '4px 10px', fontSize: '13px', color: '#fff', border: 'none', cursor: 'pointer' }}>
            {paramCode} 📋
          </button>
          <button onClick={shareRoom} style={{ ...glass, padding: '4px 10px', fontSize: '13px', color: '#fff', border: 'none', cursor: 'pointer' }}>
            📤
          </button>
        </div>
        {/* host controls */}
        {isHost && (
          <div style={{ position: 'absolute', bottom: 8, left: 8, right: 8, display: 'flex', gap: 8 }}>
            <select
              value=""
              onChange={e => {
                const ch = hostChannels.find(c => String(c.id) === e.target.value)
                if (ch) {
                  sendSync({ action: 'channel', stream_url: ch.stream_url || ch.direct_url, channel_name: ch.name })
                }
              }}
              style={{ flex: 1, padding: '8px 10px', fontSize: '12px', color: '#fff', background: 'rgba(0,0,0,0.6)', border: '1px solid rgba(255,255,255,0.2)', borderRadius: '10px' }}
            >
              <option value="" style={{ background: '#1a1a2e' }}>📺 Kanal almashtirish...</option>
              {hostChannels.map(c => <option key={c.id} value={c.id} style={{ background: '#1a1a2e' }}>{c.name}</option>)}
            </select>
            <button onClick={() => sendSync({ action: room?.is_playing ? 'pause' : 'play' })} style={{ padding: '8px 12px', borderRadius: '10px', border: 'none', background: 'rgba(0,0,0,0.6)', color: '#fff', cursor: 'pointer' }}>
              {room?.is_playing ? '⏸' : '▶️'}
            </button>
            <button onClick={endRoom} style={{ padding: '8px 12px', borderRadius: '10px', border: 'none', background: 'rgba(255,60,60,0.7)', color: '#fff', cursor: 'pointer', fontSize: '12px' }}>
              ⏹ Yopish
            </button>
          </div>
        )}
        {/* floating emoji reactions */}
        {floaters.map(f => (
          <div key={f.id} style={{ position: 'absolute', bottom: 60, left: `${10 + Math.random() * 70}%`, fontSize: '28px', animation: 'vcFloat 3s ease-out forwards', pointerEvents: 'none' }}>
            {f.emoji}
          </div>
        ))}
        <style>{`@keyframes vcFloat { 0% { transform: translateY(0); opacity: 1 } 100% { transform: translateY(-120px); opacity: 0 } }`}</style>
      </div>

      {/* Bottom chat — 60% */}
      <div style={{ flex: 1, display: 'flex', flexDirection: 'column', padding: '12px', gap: '8px', overflow: 'hidden' }}>
        <div style={{ ...glass, padding: '10px 14px', display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexShrink: 0 }}>
          <div style={{ color: '#fff', fontSize: '14px', fontWeight: 700 }}>🎬 {room?.title || 'VentoCast'} — {room?.channel_name || ''}</div>
          <div style={{ color: 'rgba(255,255,255,0.6)', fontSize: '12px' }}>{paramCode}</div>
        </div>

        {/* reaction bar */}
        <div style={{ display: 'flex', gap: '8px', justifyContent: 'center', flexShrink: 0 }}>
          {REACTIONS.map(e => (
            <button key={e} onClick={() => sendReaction(e)} style={{ fontSize: '22px', background: 'rgba(255,255,255,0.08)', border: '1px solid rgba(255,255,255,0.12)', borderRadius: '50%', width: '44px', height: '44px', cursor: 'pointer' }}>
              {e}
            </button>
          ))}
        </div>

        {/* messages */}
        <div style={{ flex: 1, overflowY: 'auto', display: 'flex', flexDirection: 'column', gap: '6px', padding: '4px' }}>
          {messages.map((m, i) => (
            <div
              key={i}
              onClick={isHost && m.user_id && m.user_id !== room?.host_id ? () => kickUser(m.user_id) : undefined}
              style={{
                ...glass, padding: '8px 12px', fontSize: '14px', alignSelf: 'flex-start', maxWidth: '85%',
                cursor: isHost && m.user_id ? 'pointer' : 'default',
              }}
              title={isHost && m.user_id ? 'Kick uchun bosing' : ''}
            >
              {m.type === 'system' ? (
                <span style={{ color: 'rgba(255,255,255,0.55)', fontSize: '12px' }}>{m.text} — {m.name}</span>
              ) : (
                <>
                  <span style={{ color: '#9b6bff', fontWeight: 700, fontSize: '12px' }}>{m.name}: </span>
                  <span style={{ color: '#fff' }}>{m.text}</span>
                </>
              )}
            </div>
          ))}
          <div ref={chatEndRef} />
        </div>

        {/* input */}
        <div style={{ display: 'flex', gap: '8px', flexShrink: 0 }}>
          <input
            value={chatText}
            onChange={e => setChatText(e.target.value)}
            onKeyDown={e => e.key === 'Enter' && sendChat()}
            maxLength={300}
            placeholder="Xabar yozing..."
            style={{ flex: 1, padding: '12px 14px', fontSize: '14px', color: '#fff', background: 'rgba(255,255,255,0.08)', border: '1px solid rgba(255,255,255,0.14)', borderRadius: '14px', outline: 'none' }}
          />
          <button onClick={sendChat} style={{ padding: '12px 18px', borderRadius: '14px', border: 'none', background: 'linear-gradient(135deg, #6a5cff, #9b6bff)', color: '#fff', fontWeight: 700, cursor: 'pointer' }}>
            ➤
          </button>
        </div>

        {error && <div style={{ padding: '8px 12px', borderRadius: '10px', background: 'rgba(255,80,80,0.15)', color: '#ffb4b4', fontSize: '13px' }}>{error}</div>}
      </div>
    </div>
  )
}
