import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
import { useNavigate } from 'react-router-dom'
import Hls from 'hls.js'
import { ventotvApi, API_BASE } from '../api'
import PageHeader from '../components/PageHeader'

const FAV_KEY = 'ventotv_favs'
const CAT_ALL = 'Hammasi'
const CAT_FAV = '⭐ Sevimlilar'

function loadFavs() {
  try { return JSON.parse(localStorage.getItem(FAV_KEY) || '[]') } catch { return [] }
}
function saveFavs(f) {
  try { localStorage.setItem(FAV_KEY, JSON.stringify(f)) } catch {}
}

function streamSrc(path) {
  const base = (API_BASE || '/api').replace(/\/api\/?$/, '')
  return `${base}${path}`
}

const VENTO_LIVE_CH = {
  id: 'vento-live',
  name: 'Vento TV (24/7)',
  category: '🎬 Vento TV',
  logo_emoji: '🎬',
  sort_order: -1,
  stream_url: '',
  direct_url: null,
  is_virtual: true,
}

export default function VentoTV() {
  const navigate = useNavigate()
  const [castCode, setCastCode] = useState('')
  const [categories, setCategories] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [activeCat, setActiveCat] = useState(CAT_ALL)
  const [query, setQuery] = useState('')
  const [favs, setFavs] = useState(loadFavs)
  const [current, setCurrent] = useState(null)
  const [liveInfo, setLiveInfo] = useState(null)
  const [schedule, setSchedule] = useState([])
  const [schedLoading, setSchedLoading] = useState(false)

  // player state
  const videoRef = useRef(null)
  const hlsRef = useRef(null)
  const [playing, setPlaying] = useState(false)
  const [buffering, setBuffering] = useState(false)
  const [streamError, setStreamError] = useState(null)
  const [volume, setVolume] = useState(1)
  const [muted, setMuted] = useState(false)
  const [audioTracks, setAudioTracks] = useState([])
  const [audioTrack, setAudioTrack] = useState(-1)
  const [levels, setLevels] = useState([])
  const [quality, setQuality] = useState(-1)
  const retryRef = useRef(0)
  const urlIdxRef = useRef(0)
  const candidatesRef = useRef([])
  const stallTimerRef = useRef(null)
  const lastTimeRef = useRef(0)
  const currentChRef = useRef(null)
  const seekToRef = useRef(0)
  const liveMetaRef = useRef(null)

  const PROMO_RE = /promo|limit|stub|banner|cinerama\.uz\/tv/i

  const clearStallTimer = useCallback(() => {
    if (stallTimerRef.current) { clearInterval(stallTimerRef.current); stallTimerRef.current = null }
  }, [])

  // Ordered failover candidates: direct stream_urls first, then per-index relay URLs
  const getCandidates = useCallback((ch) => {
    const cands = []
    const urls = ch.stream_urls || []
    urls.forEach(u => { if (u && u.startsWith('http') && !cands.includes(u)) cands.push(u) })
    urls.forEach((_, i) => {
      const relay = streamSrc(`/api/ventotv/stream/${ch.id}.m3u8?u=${i}`)
      if (!cands.includes(relay)) cands.push(relay)
    })
    if (ch.direct_url && !cands.includes(ch.direct_url)) cands.push(ch.direct_url)
    const raw = ch.stream_url || ''
    if (raw) {
      const legacy = raw.startsWith('http') ? raw : streamSrc(raw)
      if (!cands.includes(legacy)) cands.push(legacy)
    }
    return cands
  }, [])

  const switchToNext = useCallback((ch) => {
    const cands = candidatesRef.current
    urlIdxRef.current += 1
    if (urlIdxRef.current >= cands.length) {
      setStreamError('Kanal hozir ishlamayapti — barcha manbalar sinab ko\'rildi')
      setBuffering(false)
      setPlaying(false)
      return
    }
    setBuffering(true)
    startPlayback(ch)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const startStallWatch = useCallback((ch) => {
    clearStallTimer()
    lastTimeRef.current = -1
    stallTimerRef.current = setInterval(() => {
      const v = videoRef.current
      if (!v || v.paused || v.ended || v.readyState < 3) return
      if (v.currentTime === lastTimeRef.current) {
        // 4s stall — silent failover to next source
        switchToNext(ch)
      } else {
        lastTimeRef.current = v.currentTime
      }
    }, 4000)
  }, [clearStallTimer, switchToNext])

  const load = useCallback(() => {
    setLoading(true); setError(null)
    ventotvApi.channels()
      .then(r => setCategories(r.data?.categories || []))
      .catch(e => setError(e.response?.data?.detail || 'Kanallar yuklanmadi'))
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => { load() }, [load])

  const allChannels = useMemo(() => categories.flatMap(c => c.channels), [categories])

  const visible = useMemo(() => {
    let list = allChannels
    if (activeCat === CAT_FAV) list = list.filter(c => favs.includes(c.id))
    else if (activeCat !== CAT_ALL) list = list.filter(c => c.category === activeCat)
    if (query.trim()) {
      const q = query.trim().toLowerCase()
      list = list.filter(c => c.name.toLowerCase().includes(q) || c.category.toLowerCase().includes(q))
    }
    return list
  }, [allChannels, activeCat, query, favs])

  const toggleFav = (id) => {
    setFavs(prev => {
      const next = prev.includes(id) ? prev.filter(x => x !== id) : [...prev, id]
      saveFavs(next)
      return next
    })
  }

  const destroyHls = useCallback(() => {
    if (hlsRef.current) {
      try { hlsRef.current.destroy() } catch {}
      hlsRef.current = null
    }
  }, [])

  const playChannel = useCallback((ch) => {
    if (ch.is_virtual) {
      playVentoLive()
      return
    }
    urlIdxRef.current = 0
    retryRef.current = 0
    clearStallTimer()
    seekToRef.current = 0
    liveMetaRef.current = null
    setLiveInfo(null)
    setCurrent(ch)
    currentChRef.current = ch
    setStreamError(null)
    setBuffering(true)
    setPlaying(false)
    setAudioTracks([]); setAudioTrack(-1); setLevels([]); setQuality(-1)
    // defer to next tick so video element is mounted
    setTimeout(() => startPlayback(ch), 50)
  }, [playVentoLive, clearStallTimer])

  const playVentoLive = useCallback(async () => {
    setCurrent(VENTO_LIVE_CH)
    setStreamError(null)
    setBuffering(true)
    setPlaying(false)
    setAudioTracks([]); setAudioTrack(-1); setLevels([]); setQuality(-1)
    retryRef.current = 0
    urlIdxRef.current = 0
    candidatesRef.current = []
    try {
      const r = await ventotvApi.ventoLive()
      const d = r.data
      liveMetaRef.current = d
      setLiveInfo(d)
      const pseudo = {
        ...VENTO_LIVE_CH,
        name: d.title,
        stream_url: d.stream_url,
        direct_url: d.stream_url,
        is_hls: d.is_hls,
      }
      seekToRef.current = d.seek_seconds || 0
      setCurrent(pseudo)
      currentChRef.current = pseudo
      setTimeout(() => startPlayback(pseudo), 50)
    } catch (e) {
      setStreamError(e.response?.data?.detail || 'Vento TV yuklanmadi')
      setBuffering(false)
    }
  }, [])

  const startPlayback = useCallback((ch) => {
    const video = videoRef.current
    if (!video || !ch) return
    destroyHls()
    clearStallTimer()
    const cands = getCandidates(ch)
    candidatesRef.current = cands
    const idx = Math.min(urlIdxRef.current, cands.length - 1)
    const src = cands[idx] || ''
    if (!src) { setStreamError('Strim manbai topilmadi'); setBuffering(false); return }
    const seekTo = seekToRef.current || 0
    const applySeek = () => {
      if (seekTo > 0 && video.duration && isFinite(video.duration)) {
        try { video.currentTime = Math.min(seekTo, video.duration - 1) } catch {}
        seekToRef.current = 0
      }
    }
    if (ch.is_hls || src.includes('.m3u8')) {
      if (Hls.isSupported()) {
        const hls = new Hls({
          enableWorker: true,
          lowLatencyMode: true,
          backBufferLength: 30,
          maxBufferLength: 30,
          manifestLoadingMaxRetry: 3,
          levelLoadingMaxRetry: 4,
          fragLoadingMaxRetry: 6,
        })
        hlsRef.current = hls
        hls.loadSource(src)
        hls.attachMedia(video)
        hls.on(Hls.Events.MANIFEST_PARSED, () => {
          setLevels(hls.levels.map((l, i) => ({ index: i, height: l.height, bitrate: l.bitrate })))
          setAudioTracks(hls.audioTracks.map((t, i) => ({ index: i, name: t.name || t.lang || `Audio ${i + 1}` })))
          applySeek()
          startStallWatch(ch)
          video.play().catch(() => {})
        })
        hls.on(Hls.Events.AUDIO_TRACKS_UPDATED, () => {
          setAudioTracks(hls.audioTracks.map((t, i) => ({ index: i, name: t.name || t.lang || `Audio ${i + 1}` })))
        })
        hls.on(Hls.Events.LEVELS_UPDATED, () => {
          setLevels(hls.levels.map((l, i) => ({ index: i, height: l.height, bitrate: l.bitrate })))
        })
        hls.on(Hls.Events.FRAG_BUFFERED, () => setBuffering(false))
        // Silent failover: detect promo/stub/concurrency-limit fragments
        hls.on(Hls.Events.FRAG_LOADED, (_e2, data) => {
          const u = data?.frag?.url || ''
          if (PROMO_RE.test(u)) switchToNext(ch)
        })
        hls.on(Hls.Events.LEVEL_LOADED, (_e2, data) => {
          const u = data?.url || data?.details?.url || ''
          const pt = data?.details?.playlistType
          if (PROMO_RE.test(u) || pt === 'VOD') switchToNext(ch)
        })
        hls.on(Hls.Events.ERROR, (_e, data) => {
          if (!data.fatal) return
          // Fatal network error: retry same source briefly, then failover
          if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
            if (retryRef.current < 3) {
              retryRef.current += 1
              setBuffering(true)
              setTimeout(() => { try { hls.startLoad() } catch {} }, 1200 * retryRef.current)
              return
            }
            retryRef.current = 0
            switchToNext(ch)
            return
          }
          if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
            if (retryRef.current < 2) {
              retryRef.current += 1
              try { hls.recoverMediaError() } catch {}
              return
            }
            retryRef.current = 0
            switchToNext(ch)
            return
          }
          setStreamError('Strim uzildi yoki kanal hozir ishlamayapti')
          setBuffering(false)
        })
      } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
        video.src = src
        video.addEventListener('loadedmetadata', applySeek, { once: true })
        video.play().catch(() => {})
      } else {
        setStreamError('Brauzeringiz HLS ni qo\'llab-quvvatlamaydi')
        setBuffering(false)
      }
    } else {
      // Progressive MP4 (YouTube direct stream)
      video.src = src
      video.addEventListener('loadedmetadata', applySeek, { once: true })
      video.play().catch(() => {})
    }
  }, [destroyHls, getCandidates, switchToNext, startStallWatch, clearStallTimer])

  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const onPlay = () => setPlaying(true)
    const onPause = () => setPlaying(false)
    const onWaiting = () => setBuffering(true)
    const onPlaying = () => setBuffering(false)
    const onEnded = () => {
      // Vento TV 24/7: auto-advance to next queue item when current finishes
      if (current?.is_virtual) playVentoLive()
    }
    video.addEventListener('play', onPlay)
    video.addEventListener('pause', onPause)
    video.addEventListener('waiting', onWaiting)
    video.addEventListener('playing', onPlaying)
    video.addEventListener('ended', onEnded)
    return () => {
      video.removeEventListener('play', onPlay)
      video.removeEventListener('pause', onPause)
      video.removeEventListener('waiting', onWaiting)
      video.removeEventListener('playing', onPlaying)
      video.removeEventListener('ended', onEnded)
    }
  }, [current, playVentoLive])

  useEffect(() => () => { destroyHls(); clearStallTimer() }, [destroyHls, clearStallTimer])

  // Fetch EPG schedule for the active channel
  useEffect(() => {
    if (!current) { setSchedule([]); return }
    let cancelled = false
    setSchedLoading(true)
    ventotvApi.epg(current.id)
      .then(r => { if (!cancelled) setSchedule(r.data?.schedule || []) })
      .catch(() => { if (!cancelled) setSchedule([]) })
      .finally(() => { if (!cancelled) setSchedLoading(false) })
    return () => { cancelled = true }
  }, [current?.id])

  const toggleRemind = async (item) => {
    const cid = current?.is_virtual ? -1 : current?.id
    if (cid == null) return
    try {
      const r = await ventotvApi.remind({
        channel_id: cid,
        channel_name: current?.name || 'VentoTV',
        program_title: item.title,
        start_ts: item.start_ts,
      })
      setSchedule(prev => prev.map(s =>
        s.start_ts === item.start_ts ? { ...s, reminded: r.data?.reminded } : s
      ))
    } catch {}
  }

  const applyVolume = (v) => {
    setVolume(v)
    const video = videoRef.current
    if (video) video.volume = v
    if (v > 0 && muted) setMuted(false)
  }
  const toggleMute = () => {
    const video = videoRef.current
    const next = !muted
    setMuted(next)
    if (video) video.muted = next
  }
  const changeAudio = (idx) => {
    setAudioTrack(idx)
    if (hlsRef.current) hlsRef.current.audioTrack = idx
  }
  const changeQuality = (idx) => {
    setQuality(idx)
    if (hlsRef.current) hlsRef.current.currentLevel = idx
  }
  const togglePiP = async () => {
    const video = videoRef.current
    if (!video) return
    try {
      if (document.pictureInPictureElement) await document.exitPictureInPicture()
      else await video.requestPictureInPicture()
    } catch {}
  }
  const toggleFullscreen = () => {
    const video = videoRef.current
    if (!video) return
    if (document.fullscreenElement) document.exitFullscreen()
    else video.requestFullscreen?.()
  }

  const catNames = [CAT_ALL, VENTO_LIVE_CH.category, CAT_FAV, ...categories.map(c => c.name)]

  // Pinned 🎬 Vento TV (24/7) at the top of the channel list
  const showPinned = activeCat === CAT_ALL || activeCat === VENTO_LIVE_CH.category ||
    (query.trim() && query.trim().toLowerCase().includes('vento'))
  const pinnedVisible = showPinned ? [VENTO_LIVE_CH, ...visible] : visible

  return (
    <div className="page">
      <PageHeader icon="📺" title="VentoTV" subtitle="Jonli telekanallar — bepul va cheksiz" showBalance={false} />

      {/* ===== Player ===== */}
      {current && (
        <div className="glass snow-target" style={{ padding: 12, marginBottom: 16, borderRadius: 20 }}>
          <div style={{ position: 'relative', borderRadius: 14, overflow: 'hidden', background: '#000' }}>
            <video
              ref={videoRef}
              style={{ width: '100%', aspectRatio: '16/9', display: 'block', background: '#000' }}
              playsInline
              controls={false}
            />
            {buffering && (
              <div style={{ position: 'absolute', inset: 0, display: 'flex', alignItems: 'center', justifyContent: 'center', background: 'rgba(0,0,0,0.35)' }}>
                <div className="tv-spinner" />
              </div>
            )}
            {streamError && (
              <div style={{ position: 'absolute', inset: 0, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', gap: 10, background: 'rgba(0,0,0,0.6)', color: '#fff', padding: 16, textAlign: 'center' }}>
                <div style={{ fontSize: 28 }}>📡</div>
                <div style={{ fontWeight: 700 }}>{streamError}</div>
                <button className="btn btn-primary" style={{ width: 'auto', padding: '10px 22px' }} onClick={() => playChannel(current)}>🔄 Qayta urinish</button>
              </div>
            )}
            {!streamError && (
              <div style={{ position: 'absolute', top: 10, left: 10, display: 'flex', gap: 8, alignItems: 'center' }}>
                {current.is_virtual ? (
                  <span style={{ background: 'rgba(220,38,38,0.95)', color: '#fff', fontSize: 11, fontWeight: 800, padding: '3px 9px', borderRadius: 999, letterSpacing: 1 }}>🔴 JONLI</span>
                ) : (
                  <span style={{ background: 'rgba(239,68,68,0.9)', color: '#fff', fontSize: 11, fontWeight: 800, padding: '3px 9px', borderRadius: 999, letterSpacing: 1 }}>🔴 LIVE</span>
                )}
                <span style={{ background: 'rgba(0,0,0,0.55)', color: '#fff', fontSize: 12, fontWeight: 600, padding: '3px 10px', borderRadius: 999 }}>{current.logo_emoji} {current.name}</span>
              </div>
            )}
            {!streamError && current.is_virtual && liveInfo && (
              <div style={{ position: 'absolute', bottom: 10, left: 10, right: 10, background: 'rgba(0,0,0,0.6)', color: '#fff', fontSize: 11, padding: '6px 10px', borderRadius: 10 }}>
                ▶️ {liveInfo.title} • Keyingi: {liveInfo.next_title}
              </div>
            )}
          </div>

          {/* Controls */}
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 10, flexWrap: 'wrap' }}>
            <button className="btn btn-ghost" style={{ width: 'auto', padding: '8px 14px' }} onClick={() => { const v = videoRef.current; if (v) v.paused ? v.play().catch(() => {}) : v.pause() }}>
              {playing ? '⏸' : '▶️'}
            </button>
            <button className="btn btn-ghost" style={{ width: 'auto', padding: '8px 12px' }} onClick={toggleMute}>{muted || volume === 0 ? '🔇' : '🔊'}</button>
            <input
              type="range" min="0" max="1" step="0.05" value={muted ? 0 : volume}
              onChange={e => applyVolume(parseFloat(e.target.value))}
              style={{ flex: '1 1 90px', maxWidth: 160, accentColor: '#e11d48' }}
            />
            <span style={{ fontSize: 11, color: 'var(--text-muted)', minWidth: 30 }}>{Math.round((muted ? 0 : volume) * 100)}%</span>
            {audioTracks.length > 1 && (
              <select className="input" style={{ width: 'auto', padding: '6px 10px', fontSize: 12 }} value={audioTrack} onChange={e => changeAudio(parseInt(e.target.value))}>
                {audioTracks.map(t => <option key={t.index} value={t.index}>{t.name}</option>)}
              </select>
            )}
            {levels.length > 1 && (
              <select className="input" style={{ width: 'auto', padding: '6px 10px', fontSize: 12 }} value={quality} onChange={e => changeQuality(parseInt(e.target.value))}>
                <option value={-1}>Auto</option>
                {levels.map(l => <option key={l.index} value={l.index}>{l.height ? `${l.height}p` : `${Math.round(l.bitrate / 1000)}k`}</option>)}
              </select>
            )}
            <button className="btn btn-ghost" style={{ width: 'auto', padding: '8px 12px' }} onClick={togglePiP} title="Kichik oynatuv">🖼</button>
            <button className="btn btn-ghost" style={{ width: 'auto', padding: '8px 12px' }} onClick={toggleFullscreen} title="To'liq ekran">⛶</button>
            <button className="btn btn-primary" style={{ width: 'auto', padding: '8px 14px' }} onClick={() => navigate('/cast', { state: { channel: current } })} title="VentoCast Watch Party">🎬 Watch Party</button>
            <button className="btn btn-ghost" style={{ width: 'auto', padding: '8px 12px' }} onClick={() => setCurrent(null)} title="Yopish">✕</button>
          </div>
        </div>
      )}

      {/* ===== VentoCast entry card ===== */}
      <div className="glass snow-target" style={{ padding: '14px 16px', marginBottom: 16, borderRadius: 20, display: 'flex', alignItems: 'center', gap: 12 }}>
        <div style={{ fontSize: 28 }}>🎬</div>
        <div style={{ flex: 1 }}>
          <div style={{ color: '#fff', fontWeight: 700, fontSize: 14 }}>VentoCast — Watch Party</div>
          <div style={{ color: 'var(--text-muted)', fontSize: 12 }}>Sinxron chat va jonli tomosha</div>
        </div>
        <input
          className="input"
          style={{ width: 110, padding: '8px 10px', fontSize: 14, textAlign: 'center', letterSpacing: '0.2em' }}
          inputMode="numeric" maxLength={6} placeholder="Kod"
          value={castCode}
          onChange={e => setCastCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
        />
        <button
          className="btn btn-primary"
          style={{ width: 'auto', padding: '8px 14px' }}
          onClick={() => {
            const code = castCode.trim()
            if (code.length === 6) navigate(`/cast/${code}`)
            else navigate('/cast')
          }}
        >
          🎬
        </button>
      </div>

      {/* ===== Search ===== */}
      <div className="input-group" style={{ marginBottom: 12 }}>
        <input
          className="input"
          placeholder="🔍 Kanal qidirish..."
          value={query}
          onChange={e => setQuery(e.target.value)}
        />
      </div>

      {/* ===== Category pills ===== */}
      <div style={{ display: 'flex', gap: 8, overflowX: 'auto', paddingBottom: 10, marginBottom: 12, scrollbarWidth: 'none' }}>
        {catNames.map(cat => (
          <button
            key={cat}
            onClick={() => setActiveCat(cat)}
            style={{
              flex: '0 0 auto', padding: '8px 16px', borderRadius: 999, fontSize: 13, fontWeight: 600,
              border: activeCat === cat ? '1px solid rgba(225,29,72,0.6)' : '1px solid rgba(255,255,255,0.12)',
              background: activeCat === cat ? 'rgba(225,29,72,0.18)' : 'rgba(255,255,255,0.05)',
              color: activeCat === cat ? '#fda4af' : 'var(--text)',
              cursor: 'pointer',
            }}
          >
            {cat}
          </button>
        ))}
      </div>

      {/* ===== EPG schedule ===== */}
      {current && (
        <div className="glass" style={{ padding: 14, marginBottom: 16, borderRadius: 18 }}>
          <div style={{ fontWeight: 800, fontSize: 14, marginBottom: 10 }}>📋 Bugungi dasturlar</div>
          {schedLoading ? (
            <div style={{ color: 'var(--text-muted)', fontSize: 13, padding: '8px 0' }}>⏳ Yuklanmoqda...</div>
          ) : schedule.length === 0 ? (
            <div style={{ color: 'var(--text-muted)', fontSize: 13, padding: '8px 0' }}>
              {current.is_virtual ? 'Pleylist bo\'sh' : 'Bugungi dastur jadvali topilmadi'}
            </div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6, maxHeight: 260, overflowY: 'auto' }}>
              {schedule.map((item, i) => (
                <div key={i} style={{
                  display: 'flex', alignItems: 'center', gap: 10,
                  padding: '8px 10px', borderRadius: 12,
                  background: item.is_live ? 'rgba(34,197,94,0.12)' : 'rgba(255,255,255,0.04)',
                  border: item.is_live ? '1px solid rgba(34,197,94,0.35)' : '1px solid transparent',
                }}>
                  <div style={{ minWidth: 44, fontWeight: 700, fontSize: 13, color: 'var(--text-muted)' }}>{item.start_time}</div>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ fontWeight: 600, fontSize: 13, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{item.title}</div>
                    {item.is_live && <div style={{ fontSize: 10, fontWeight: 800, color: '#22c55e', letterSpacing: 0.5 }}>🟢 EFIRDA</div>}
                  </div>
                  {!item.is_live && (
                    <button
                      className="btn btn-ghost"
                      style={{ width: 'auto', padding: '5px 10px', fontSize: 11, flexShrink: 0 }}
                      onClick={() => toggleRemind(item)}
                    >
                      {item.reminded ? '✅ Belgilangan' : '🔔 Eslatish'}
                    </button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {/* ===== Channel grid ===== */}
      {loading ? (
        <div style={{ textAlign: 'center', padding: 40, color: 'var(--text-muted)' }}>⏳ Kanallar yuklanmoqda...</div>
      ) : error ? (
        <div className="glass" style={{ padding: 20, textAlign: 'center' }}>
          <div style={{ fontSize: 30, marginBottom: 8 }}>📡</div>
          <div style={{ marginBottom: 12 }}>{error}</div>
          <button className="btn btn-primary" style={{ width: 'auto', padding: '10px 22px' }} onClick={load}>🔄 Qayta urinish</button>
        </div>
      ) : pinnedVisible.length === 0 ? (
        <div className="glass" style={{ padding: 24, textAlign: 'center', color: 'var(--text-muted)' }}>
          {activeCat === CAT_FAV ? '⭐ Hali sevimli kanal yo\'q. Yulduzcha bilan belgilang!' : 'Hech qanday kanal topilmadi'}
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 10 }}>
          {pinnedVisible.map(ch => {
            const isCurrent = current?.id === ch.id
            const isFav = favs.includes(ch.id)
            return (
              <div
                key={ch.id}
                onClick={() => playChannel(ch)}
                className="glass snow-target"
                style={{
                  padding: 12, borderRadius: 16, cursor: 'pointer', position: 'relative',
                  border: isCurrent ? '1px solid rgba(225,29,72,0.55)' : undefined,
                  background: isCurrent ? 'rgba(225,29,72,0.08)' : undefined,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 8 }}>
                  <span style={{ fontSize: 26 }}>{ch.logo_emoji}</span>
                  <button
                    onClick={e => { e.stopPropagation(); toggleFav(ch.id) }}
                    style={{ background: 'none', border: 'none', cursor: 'pointer', fontSize: 16, padding: 2 }}
                    title={isFav ? 'Sevimlilardan olib tashlash' : 'Sevimlilarga qo\'shish'}
                  >
                    {isFav ? '⭐' : '☆'}
                  </button>
                </div>
                <div style={{ fontWeight: 700, fontSize: 13, lineHeight: 1.3, marginBottom: 4 }}>{ch.name}</div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>{ch.category}</div>
                {isCurrent && (
                  <div style={{ position: 'absolute', top: 10, right: 34, background: ch.is_virtual ? 'rgba(220,38,38,0.95)' : 'rgba(239,68,68,0.9)', color: '#fff', fontSize: 9, fontWeight: 800, padding: '2px 7px', borderRadius: 999 }}>{ch.is_virtual ? 'JONLI' : 'LIVE'}</div>
                )}
              </div>
            )
          })}
        </div>
      )}

      <style>{`
        .tv-spinner {
          width: 44px; height: 44px; border-radius: 50%;
          border: 3px solid rgba(255,255,255,0.25); border-top-color: #fff;
          animation: tv-spin 0.9s linear infinite;
        }
        @keyframes tv-spin { to { transform: rotate(360deg); } }
      `}</style>
    </div>
  )
}
