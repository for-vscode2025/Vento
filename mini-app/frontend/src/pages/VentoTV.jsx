import { useState, useEffect, useRef, useCallback, useMemo } from 'react'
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

export default function VentoTV() {
  const [categories, setCategories] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [activeCat, setActiveCat] = useState(CAT_ALL)
  const [query, setQuery] = useState('')
  const [favs, setFavs] = useState(loadFavs)
  const [current, setCurrent] = useState(null)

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
    setCurrent(ch)
    setStreamError(null)
    setBuffering(true)
    setPlaying(false)
    setAudioTracks([]); setAudioTrack(-1); setLevels([]); setQuality(-1)
    retryRef.current = 0
    // defer to next tick so video element is mounted
    setTimeout(() => startPlayback(ch), 50)
  }, [])

  const startPlayback = useCallback((ch) => {
    const video = videoRef.current
    if (!video || !ch) return
    destroyHls()
    const src = streamSrc(ch.stream_url)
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
        video.play().catch(() => {})
      })
      hls.on(Hls.Events.AUDIO_TRACKS_UPDATED, () => {
        setAudioTracks(hls.audioTracks.map((t, i) => ({ index: i, name: t.name || t.lang || `Audio ${i + 1}` })))
      })
      hls.on(Hls.Events.LEVELS_UPDATED, () => {
        setLevels(hls.levels.map((l, i) => ({ index: i, height: l.height, bitrate: l.bitrate })))
      })
      hls.on(Hls.Events.FRAG_BUFFERED, () => setBuffering(false))
      hls.on(Hls.Events.ERROR, (_e, data) => {
        if (!data.fatal) return
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR && retryRef.current < 5) {
          retryRef.current += 1
          setBuffering(true)
          setTimeout(() => { try { hls.startLoad() } catch {} }, 1200 * retryRef.current)
          return
        }
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR && retryRef.current < 3) {
          retryRef.current += 1
          try { hls.recoverMediaError() } catch {}
          return
        }
        setStreamError('Strim uzildi yoki kanal hozir ishlamayapti')
        setBuffering(false)
      })
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = src
      video.play().catch(() => {})
    } else {
      setStreamError('Brauzeringiz HLS ni qo\'llab-quvvatlamaydi')
      setBuffering(false)
    }
  }, [destroyHls])

  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const onPlay = () => setPlaying(true)
    const onPause = () => setPlaying(false)
    const onWaiting = () => setBuffering(true)
    const onPlaying = () => setBuffering(false)
    video.addEventListener('play', onPlay)
    video.addEventListener('pause', onPause)
    video.addEventListener('waiting', onWaiting)
    video.addEventListener('playing', onPlaying)
    return () => {
      video.removeEventListener('play', onPlay)
      video.removeEventListener('pause', onPause)
      video.removeEventListener('waiting', onWaiting)
      video.removeEventListener('playing', onPlaying)
    }
  }, [current])

  useEffect(() => () => destroyHls(), [destroyHls])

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

  const catNames = [CAT_ALL, CAT_FAV, ...categories.map(c => c.name)]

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
                <span style={{ background: 'rgba(239,68,68,0.9)', color: '#fff', fontSize: 11, fontWeight: 800, padding: '3px 9px', borderRadius: 999, letterSpacing: 1 }}>🔴 LIVE</span>
                <span style={{ background: 'rgba(0,0,0,0.55)', color: '#fff', fontSize: 12, fontWeight: 600, padding: '3px 10px', borderRadius: 999 }}>{current.logo_emoji} {current.name}</span>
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
            <button className="btn btn-ghost" style={{ width: 'auto', padding: '8px 12px' }} onClick={() => setCurrent(null)} title="Yopish">✕</button>
          </div>
        </div>
      )}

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

      {/* ===== Channel grid ===== */}
      {loading ? (
        <div style={{ textAlign: 'center', padding: 40, color: 'var(--text-muted)' }}>⏳ Kanallar yuklanmoqda...</div>
      ) : error ? (
        <div className="glass" style={{ padding: 20, textAlign: 'center' }}>
          <div style={{ fontSize: 30, marginBottom: 8 }}>📡</div>
          <div style={{ marginBottom: 12 }}>{error}</div>
          <button className="btn btn-primary" style={{ width: 'auto', padding: '10px 22px' }} onClick={load}>🔄 Qayta urinish</button>
        </div>
      ) : visible.length === 0 ? (
        <div className="glass" style={{ padding: 24, textAlign: 'center', color: 'var(--text-muted)' }}>
          {activeCat === CAT_FAV ? '⭐ Hali sevimli kanal yo\'q. Yulduzcha bilan belgilang!' : 'Hech qanday kanal topilmadi'}
        </div>
      ) : (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(150px, 1fr))', gap: 10 }}>
          {visible.map(ch => {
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
                  <div style={{ position: 'absolute', top: 10, right: 34, background: 'rgba(239,68,68,0.9)', color: '#fff', fontSize: 9, fontWeight: 800, padding: '2px 7px', borderRadius: 999 }}>LIVE</div>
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
