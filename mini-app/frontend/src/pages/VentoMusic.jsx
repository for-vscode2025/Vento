import { useState, useRef, useCallback, useEffect } from 'react'
import { musicApi } from '../api'
import PageHeader from '../components/PageHeader'

const glass = {
  background: 'rgba(255,255,255,0.08)',
  backdropFilter: 'blur(24px) saturate(160%)',
  WebkitBackdropFilter: 'blur(24px) saturate(160%)',
  border: '1px solid rgba(255,255,255,0.14)',
  borderRadius: '24px',
  boxShadow: '0 8px 32px rgba(0,0,0,0.25)',
}

const RED = '#FF3B5C'
const SILVER = '#9CA3AF'
const EMERALD = '#10B981'

function parseLrc(synced) {
  if (!synced) return []
  const out = []
  for (const line of synced.split('\n')) {
    const m = line.match(/\[(\d+):(\d+(?:\.\d+)?)\](.*)/)
    if (!m) continue
    out.push({ t: parseInt(m[1], 10) * 60 + parseFloat(m[2]), text: m[3].trim() })
  }
  out.sort((a, b) => a.t - b.t)
  return out
}

// Autocorrelation pitch detection (85Hz - 1100Hz vocal band)
function autoCorrelate(buf, sampleRate, minHz = 85, maxHz = 1100) {
  const SIZE = buf.length
  let rms = 0
  for (let i = 0; i < SIZE; i++) rms += buf[i] * buf[i]
  rms = Math.sqrt(rms / SIZE)
  if (rms < 0.01) return { hz: 0, rms }
  const minLag = Math.floor(sampleRate / maxHz)
  const maxLag = Math.min(Math.floor(sampleRate / minHz), SIZE - 1)
  let bestLag = -1, bestCorr = 0
  for (let lag = minLag; lag <= maxLag; lag++) {
    let corr = 0
    for (let i = 0; i < SIZE - lag; i++) corr += buf[i] * buf[i + lag]
    corr /= (SIZE - lag)
    if (corr > bestCorr) { bestCorr = corr; bestLag = lag }
  }
  if (bestLag <= 0 || bestCorr < 0.3) return { hz: 0, rms }
  return { hz: sampleRate / bestLag, rms }
}

function rankBadge(score) {
  if (score >= 9.0) return { icon: '🏆', label: 'Original Daraja' }
  if (score >= 7.5) return { icon: '🌟', label: 'Pro Vokal' }
  if (score >= 5.0) return { icon: '🎤', label: 'Yaxshi Ijro' }
  return { icon: '🎧', label: 'Mashq Qilish Kerak' }
}

export default function VentoMusic() {
  // ---------- UI state ----------
  const [query, setQuery] = useState('')
  const [results, setResults] = useState([])
  const [searching, setSearching] = useState(false)
  const [track, setTrack] = useState(null)       // selected track dict
  const [lyrics, setLyrics] = useState(null)     // { plain_lyrics, synced_lyrics }
  const [lyricsLoading, setLyricsLoading] = useState(false)
  const [error, setError] = useState(null)
  const [recognizing, setRecognizing] = useState(false)
  const [recording, setRecording] = useState(false)
  const [sentChat, setSentChat] = useState(false)

  // ---------- Karaoke state ----------
  const [karaokeOn, setKaraokeOn] = useState(false)
  const [micError, setMicError] = useState(null)
  const [liveScore, setLiveScore] = useState(null) // { score, pct }
  const [result, setResult] = useState(null)       // final result card

  // ---------- Refs ----------
  const audioRef = useRef(null)
  const fileInputRef = useRef(null)
  const mediaRecorderRef = useRef(null)
  const chunksRef = useRef([])
  const canvasRef = useRef(null)
  const rafRef = useRef(0)
  const framesRef = useRef([])          // { t, refHz, userHz, refRms, userRms }
  const trackAnalyserRef = useRef(null) // { analyser, ctx, source, fallback }
  const micRef = useRef(null)           // { stream, ctx, analyser, source }
  const trackStartRef = useRef(0)
  const scoreAccRef = useRef({ pitchSum: 0, pitchN: 0, rhythmSum: 0, rhythmN: 0 })
  const lrcLinesRef = useRef([])

  const lrcLines = lyrics?.synced_lyrics ? parseLrc(lyrics.synced_lyrics) : []
  lrcLinesRef.current = lrcLines

  // ---------- Cleanup on unmount ----------
  useEffect(() => () => { stopKaraoke(true) }, [])

  // ---------- Search ----------
  const doSearch = useCallback(async (q) => {
    const queryStr = (q ?? query).trim()
    if (!queryStr) return
    setSearching(true)
    setError(null)
    setResults([])
    setTrack(null)
    try {
      const r = await musicApi.search(queryStr, 8)
      setResults(r.data?.results || [])
    } catch (e) {
      setError(e?.response?.data?.detail || e.message || 'Qidiruv xatosi')
    } finally {
      setSearching(false)
    }
  }, [query])

  // ---------- Select track ----------
  const selectTrack = useCallback(async (t) => {
    setTrack(t)
    setLyrics(null)
    setResult(null)
    setLiveScore(null)
    setLyricsLoading(true)
    try {
      const r = await musicApi.lyrics(t.artist || '', t.title || '')
      setLyrics(r.data)
    } catch {
      setLyrics({ plain_lyrics: '', synced_lyrics: '' })
    } finally {
      setLyricsLoading(false)
    }
  }, [])

  // ---------- Recognize (file upload / mic record) ----------
  const recognizeFile = useCallback(async (file) => {
    if (!file) return
    if (file.size > 8 * 1024 * 1024) { setError('Fayl 8MB dan katta'); return }
    setRecognizing(true)
    setError(null)
    try {
      const r = await musicApi.recognize(file)
      const t = r.track
      const tr = {
        id: t.id, title: t.title, artist: t.artist, album: t.album || '',
        cover_url: t.cover_url || '', preview_url: t.preview_url || '',
        duration: t.duration || 0, source: t.source || 'shazam',
      }
      setTrack(tr)
      setResults([tr])
      setLyrics(r.lyrics || null)
      setLyricsLoading(false)
    } catch (e) {
      setError(e?.message || 'Qo\'shiq aniqlanmadi')
    } finally {
      setRecognizing(false)
    }
  }, [])

  const startRecording = useCallback(async () => {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      const rec = new MediaRecorder(stream)
      chunksRef.current = []
      rec.ondataavailable = (e) => { if (e.data.size) chunksRef.current.push(e.data) }
      rec.onstop = async () => {
        stream.getTracks().forEach(tr => tr.stop())
        const blob = new Blob(chunksRef.current, { type: rec.mimeType || 'audio/webm' })
        const file = new File([blob], 'snippet.webm', { type: blob.type })
        setRecording(false)
        await recognizeFile(file)
      }
      mediaRecorderRef.current = rec
      rec.start()
      setRecording(true)
    } catch {
      setError('Mikrofon ruxsati berilmadi')
    }
  }, [recognizeFile])

  const stopRecording = useCallback(() => {
    try { mediaRecorderRef.current?.stop() } catch {}
    setRecording(false)
  }, [])

  // ---------- Karaoke engine ----------
  const setupTrackAnalysis = useCallback(() => {
    const audio = audioRef.current
    if (!audio) return null
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext
      const ctx = new AudioCtx()
      const source = ctx.createMediaElementSource(audio)
      const analyser = ctx.createAnalyser()
      analyser.fftSize = 2048
      source.connect(analyser)
      analyser.connect(ctx.destination)
      audio.crossOrigin = 'anonymous'
      return { ctx, analyser, source, fallback: false }
    } catch {
      // CORS blocked — synthesize reference from LRC cadence
      return { ctx: null, analyser: null, source: null, fallback: true }
    }
  }, [])

  const setupMic = useCallback(async () => {
    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true },
    })
    const AudioCtx = window.AudioContext || window.webkitAudioContext
    const ctx = new AudioCtx()
    const source = ctx.createMediaStreamSource(stream)
    const analyser = ctx.createAnalyser()
    analyser.fftSize = 2048
    source.connect(analyser)
    return { stream, ctx, analyser, source }
  }, [])

  const synthRef = useCallback((t) => {
    // Fallback reference contour from synced lyric cadence
    const lines = lrcLinesRef.current
    if (!lines.length) return { hz: 220, rms: 0.3 }
    let idx = 0
    for (let i = 0; i < lines.length; i++) {
      if (lines[i].t <= t) idx = i; else break
    }
    const line = lines[idx]
    const next = lines[idx + 1]
    const lineEnd = next ? next.t : t + 4
    const phase = Math.min(1, Math.max(0, (t - line.t) / Math.max(0.5, lineEnd - line.t)))
    const hz = 200 + 60 * Math.sin(phase * Math.PI * 2) + (idx % 3) * 20
    const rms = 0.25 + 0.55 * Math.abs(Math.sin(phase * Math.PI * 4))
    return { hz, rms }
  }, [])

  const startKaraoke = useCallback(async () => {
    if (!track?.preview_url) { setError('Bu trek uchun preview yo\'q'); return }
    setMicError(null)
    setResult(null)
    setLiveScore(null)
    framesRef.current = []
    scoreAccRef.current = { pitchSum: 0, pitchN: 0, rhythmSum: 0, rhythmN: 0 }
    try {
      const mic = await setupMic()
      micRef.current = mic
    } catch {
      setMicError('Mikrofon ruxsati berilmadi — Karaoke rejimi uchun mikrofon kerak.')
      setKaraokeOn(false)
      return
    }
    const ta = setupTrackAnalysis()
    trackAnalyserRef.current = ta
    setKaraokeOn(true)
  }, [track, setupMic, setupTrackAnalysis])

  const stopKaraoke = useCallback((silent = false) => {
    cancelAnimationFrame(rafRef.current)
    try { micRef.current?.stream?.getTracks().forEach(t => t.stop()) } catch {}
    try { micRef.current?.ctx?.close() } catch {}
    try { trackAnalyserRef.current?.ctx?.close() } catch {}
    micRef.current = null
    trackAnalyserRef.current = null
    if (!silent) setKaraokeOn(false)
  }, [])

  const finishKaraoke = useCallback(() => {
    const acc = scoreAccRef.current
    const pitchAvg = acc.pitchN ? acc.pitchSum / acc.pitchN : 0
    const rhythmAvg = acc.rhythmN ? acc.rhythmSum / acc.rhythmN : 0
    const similarity = Math.round((pitchAvg * 0.6 + rhythmAvg * 0.4) * 100)
    const scoreOutOf10 = Number((similarity / 10).toFixed(1))
    const badge = rankBadge(scoreOutOf10)
    setResult({
      score: scoreOutOf10,
      pct: similarity,
      pitch: Number((pitchAvg * 10).toFixed(1)),
      rhythm: Number((rhythmAvg * 10).toFixed(1)),
      badge,
    })
    setLiveScore(null)
    stopKaraoke(true)
    setKaraokeOn(false)
  }, [stopKaraoke])

  // ---------- rAF analysis loop ----------
  useEffect(() => {
    if (!karaokeOn) return
    const audio = audioRef.current
    const canvas = canvasRef.current
    if (!audio || !canvas) return
    const ctx2d = canvas.getContext('2d')
    const mic = micRef.current
    const ta = trackAnalyserRef.current
    if (!mic || !ta) return

    const micData = new Float32Array(mic.analyser.fftSize)
    const trackData = ta.analyser ? new Float32Array(ta.analyser.fftSize) : null
    const freqData = ta.analyser ? new Uint8Array(ta.analyser.frequencyBinCount) : null

    trackStartRef.current = audio.currentTime || 0

    const loop = () => {
      rafRef.current = requestAnimationFrame(loop)
      const now = performance.now()
      const t = (audio.currentTime || 0) - trackStartRef.current

      // --- User mic pitch ---
      mic.analyser.getFloatTimeDomainData(micData)
      const user = autoCorrelate(micData, mic.ctx.sampleRate)

      // --- Track reference pitch ---
      let ref = { hz: 0, rms: 0 }
      if (ta.fallback || !ta.analyser) {
        ref = synthRef(Math.max(0, t))
      } else {
        ta.analyser.getFloatTimeDomainData(trackData)
        const p = autoCorrelate(trackData, ta.ctx.sampleRate)
        // Vocal-band energy as RMS proxy
        ta.analyser.getByteFrequencyData(freqData)
        let energy = 0, count = 0
        const nyq = ta.ctx.sampleRate / 2
        const binHz = nyq / freqData.length
        for (let i = Math.floor(85 / binHz); i <= Math.min(freqData.length - 1, Math.floor(1100 / binHz)); i++) {
          energy += freqData[i]; count++
        }
        ref = { hz: p.hz, rms: count ? (energy / count) / 255 : 0 }
      }

      // --- Scoring ---
      if (user.hz > 0 && ref.hz > 0) {
        const cents = Math.abs(1200 * Math.log2(user.hz / ref.hz))
        const pitchScore = Math.max(0, 1 - cents / 1200)
        scoreAccRef.current.pitchSum += pitchScore
        scoreAccRef.current.pitchN += 1
      }
      if (user.rms > 0.02 && ref.rms > 0.05) {
        const rhythmScore = Math.max(0, 1 - Math.abs(user.rms - ref.rms) * 2)
        scoreAccRef.current.rhythmSum += rhythmScore
        scoreAccRef.current.rhythmN += 1
      }

      // --- Store frame ---
      framesRef.current.push({ t, refHz: ref.hz, userHz: user.hz, refRms: ref.rms, userRms: user.rms })
      if (framesRef.current.length > 400) framesRef.current.shift()

      // --- Live score ---
      const acc = scoreAccRef.current
      if (acc.pitchN > 10) {
        const pitchAvg = acc.pitchSum / acc.pitchN
        const rhythmAvg = acc.rhythmN ? acc.rhythmSum / acc.rhythmN : 0
        const pct = Math.round((pitchAvg * 0.6 + rhythmAvg * 0.4) * 100)
        setLiveScore({ score: Number((pct / 10).toFixed(1)), pct })
      }

      // --- Draw canvas ---
      drawCanvas(ctx2d, canvas, framesRef.current, t)
    }

    rafRef.current = requestAnimationFrame(loop)
    return () => cancelAnimationFrame(rafRef.current)
  }, [karaokeOn, synthRef])

  const drawCanvas = (ctx2d, canvas, frames, tNow) => {
    const W = canvas.width = canvas.clientWidth * devicePixelRatio
    const H = canvas.height = canvas.clientHeight * devicePixelRatio
    ctx2d.clearRect(0, 0, W, H)
    const windowSec = 8
    const t0 = tNow - windowSec
    const xOf = (t) => ((t - t0) / windowSec) * W
    const yOfHz = (hz) => {
      // log scale 85..1100Hz -> bottom..top
      const lo = Math.log2(85), hi = Math.log2(1100)
      const v = hz > 0 ? Math.log2(hz) : lo
      return H - ((Math.min(hi, Math.max(lo, v)) - lo) / (hi - lo)) * H * 0.9 - H * 0.05
    }

    // Grid
    ctx2d.strokeStyle = 'rgba(255,255,255,0.06)'
    ctx2d.lineWidth = 1
    for (let i = 1; i < 4; i++) {
      ctx2d.beginPath()
      ctx2d.moveTo(0, (H / 4) * i)
      ctx2d.lineTo(W, (H / 4) * i)
      ctx2d.stroke()
    }

    const plot = (key, color, glow) => {
      ctx2d.beginPath()
      let started = false
      for (const f of frames) {
        if (f.t < t0) continue
        const hz = f[key]
        if (!hz) { started = false; continue }
        const x = xOf(f.t), y = yOfHz(hz)
        if (!started) { ctx2d.moveTo(x, y); started = true }
        else ctx2d.lineTo(x, y)
      }
      ctx2d.strokeStyle = color
      ctx2d.lineWidth = 2.5 * devicePixelRatio
      ctx2d.shadowColor = glow
      ctx2d.shadowBlur = 12 * devicePixelRatio
      ctx2d.stroke()
      ctx2d.shadowBlur = 0
    }

    plot('refHz', RED, RED)
    // User line: emerald when close to reference, else silver
    ctx2d.beginPath()
    let started = false
    let lastMatch = false
    for (const f of frames) {
      if (f.t < t0) continue
      if (!f.userHz) { started = false; continue }
      const match = f.refHz > 0 && Math.abs(1200 * Math.log2(f.userHz / f.refHz)) < 120
      const x = xOf(f.t), y = yOfHz(f.userHz)
      if (!started || match !== lastMatch) {
        if (started) ctx2d.stroke()
        ctx2d.beginPath()
        ctx2d.moveTo(x, y)
        started = true
        lastMatch = match
      } else {
        ctx2d.lineTo(x, y)
      }
      // color per segment handled by stroking twice below
    }
    ctx2d.strokeStyle = SILVER
    ctx2d.lineWidth = 2 * devicePixelRatio
    ctx2d.stroke()
  }

  // ---------- Send to chat ----------
  const sendToChat = useCallback(async () => {
    if (!track) return
    setSentChat(true)
    try {
      const plain = lyrics?.plain_lyrics || ''
      const synced = lyrics?.synced_lyrics || ''
      await musicApi.sendToChat({
        title: track.title,
        artist: track.artist || '',
        album: track.album || '',
        cover_url: track.cover_url || '',
        preview_url: track.preview_url || '',
        lyrics: plain || synced,
      })
    } catch (e) {
      setError(e?.response?.data?.detail || 'Yuborib bo\'lmadi')
      setSentChat(false)
    }
  }, [track, lyrics])

  const fmtDur = (s) => s ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` : ''

  return (
    <div className="page" style={{ position: 'relative', overflow: 'hidden' }}>
      <PageHeader icon="🎵" title="VentoMusic" subtitle="Shazam uslubida tanish, qidiruv va Karaoke" />

      {/* Ambient blurred background from cover */}
      {track?.cover_url && (
        <div style={{
          position: 'fixed', inset: 0, zIndex: 0, pointerEvents: 'none',
          backgroundImage: `url(${track.cover_url})`,
          backgroundSize: 'cover', backgroundPosition: 'center',
          filter: 'blur(60px) saturate(180%)', opacity: 0.35,
        }} />
      )}

      <div style={{ position: 'relative', zIndex: 1, display: 'flex', flexDirection: 'column', gap: 14 }}>
        {error && (
          <div style={{ ...glass, padding: '12px 16px', color: '#fca5a5', fontSize: 14 }}>⚠️ {error}</div>
        )}
        {micError && (
          <div style={{ ...glass, padding: '12px 16px', color: '#fbbf24', fontSize: 14 }}>🎤 {micError}</div>
        )}

        {/* Search bar */}
        <div style={{ display: 'flex', gap: 8 }}>
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && doSearch()}
            placeholder="Qo'shiq yoki artist nomi..."
            style={{
              flex: 1, padding: '14px 18px', borderRadius: 18, border: '1px solid rgba(255,255,255,0.14)',
              background: 'rgba(255,255,255,0.08)', backdropFilter: 'blur(20px)',
              color: '#fff', fontSize: 15, outline: 'none',
            }}
          />
          <button onClick={() => doSearch()} disabled={searching}
            style={{
              padding: '14px 20px', borderRadius: 18, border: 'none', cursor: 'pointer',
              background: 'linear-gradient(135deg,#6366f1,#8b5cf6)', color: '#fff', fontWeight: 700, fontSize: 15,
              opacity: searching ? 0.6 : 1,
            }}>
            {searching ? '⏳' : '🔍'}
          </button>
        </div>

        {/* Recognize row */}
        <div style={{ display: 'flex', gap: 8 }}>
          <input
            ref={fileInputRef}
            type="file"
            accept="audio/*,video/*"
            style={{ display: 'none' }}
            onChange={(e) => { recognizeFile(e.target.files?.[0]); e.target.value = '' }}
          />
          <button onClick={() => fileInputRef.current?.click()} disabled={recognizing}
            style={{
              flex: 1, padding: '12px 14px', borderRadius: 16, cursor: 'pointer',
              background: 'rgba(255,255,255,0.08)', border: '1px solid rgba(255,255,255,0.14)',
              color: '#fff', fontWeight: 600, fontSize: 14,
            }}>
            {recognizing ? '🎧 Aniqlanmoqda...' : '🎧 Audio fayldan aniqlash'}
          </button>
          {recording ? (
            <button onClick={stopRecording}
              style={{
                flex: 1, padding: '12px 14px', borderRadius: 16, cursor: 'pointer',
                background: 'rgba(239,68,68,0.25)', border: '1px solid rgba(239,68,68,0.5)',
                color: '#fff', fontWeight: 700, fontSize: 14,
              }}>
              ⏹ To'xtatish ({'>'}3s)
            </button>
          ) : (
            <button onClick={startRecording}
              style={{
                flex: 1, padding: '12px 14px', borderRadius: 16, cursor: 'pointer',
                background: 'rgba(16,185,129,0.2)', border: '1px solid rgba(16,185,129,0.4)',
                color: '#fff', fontWeight: 700, fontSize: 14,
              }}>
              🎤 Mic'dan aniqlash
            </button>
          )}
        </div>

        {/* Results list */}
        {results.length > 0 && !track && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {results.map((t, i) => (
              <button key={t.id || i} onClick={() => selectTrack(t)}
                style={{
                  ...glass, display: 'flex', alignItems: 'center', gap: 12, padding: '12px 14px',
                  cursor: 'pointer', textAlign: 'left', color: '#fff',
                }}>
                {t.cover_url ? (
                  <img src={t.cover_url} alt="" style={{ width: 48, height: 48, borderRadius: 12, objectFit: 'cover' }} />
                ) : (
                  <div style={{ width: 48, height: 48, borderRadius: 12, background: 'rgba(255,255,255,0.1)' }} />
                )}
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ fontWeight: 700, fontSize: 15, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{t.title}</div>
                  <div style={{ fontSize: 13, color: 'rgba(255,255,255,0.6)' }}>{t.artist} {fmtDur(t.duration) && `• ${fmtDur(t.duration)}`}</div>
                </div>
                <span style={{ fontSize: 18 }}>🎵</span>
              </button>
            ))}
          </div>
        )}

        {/* Track card */}
        {track && (
          <div style={{ ...glass, padding: 18, display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div style={{ display: 'flex', gap: 14, alignItems: 'center' }}>
              {track.cover_url ? (
                <img src={track.cover_url} alt="" style={{ width: 88, height: 88, borderRadius: 18, objectFit: 'cover', boxShadow: '0 8px 24px rgba(0,0,0,0.4)' }} />
              ) : (
                <div style={{ width: 88, height: 88, borderRadius: 18, background: 'rgba(255,255,255,0.1)' }} />
              )}
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontWeight: 800, fontSize: 18, color: '#fff' }}>{track.title}</div>
                <div style={{ fontSize: 14, color: 'rgba(255,255,255,0.65)' }}>{track.artist}</div>
                {track.album && <div style={{ fontSize: 12, color: 'rgba(255,255,255,0.45)' }}>💿 {track.album}</div>}
                <div style={{ fontSize: 12, color: 'rgba(255,255,255,0.45)', marginTop: 2 }}>
                  {track.source === 'shazam' ? '🎯 Shazam' : track.source} {fmtDur(track.duration) && `• ${fmtDur(track.duration)}`}
                </div>
              </div>
            </div>

            {/* Preview player */}
            {track.preview_url && (
              <audio ref={audioRef} src={track.preview_url} crossOrigin="anonymous" controls
                style={{ width: '100%', height: 36, borderRadius: 12 }} />
            )}

            {/* Karaoke controls */}
            {track.preview_url && (
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                {!karaokeOn && !result && (
                  <button onClick={startKaraoke}
                    style={{
                      flex: 1, minWidth: 140, padding: '12px 14px', borderRadius: 16, cursor: 'pointer',
                      background: 'linear-gradient(135deg,#FF3B5C,#8b5cf6)', border: 'none',
                      color: '#fff', fontWeight: 800, fontSize: 15,
                    }}>
                    🎤 Karaoke Rejimi
                  </button>
                )}
                {karaokeOn && (
                  <button onClick={finishKaraoke}
                    style={{
                      flex: 1, minWidth: 140, padding: '12px 14px', borderRadius: 16, cursor: 'pointer',
                      background: 'rgba(239,68,68,0.25)', border: '1px solid rgba(239,68,68,0.5)',
                      color: '#fff', fontWeight: 800, fontSize: 15,
                    }}>
                    ⏹ Natijani ko'rish
                  </button>
                )}
                <button onClick={sendToChat} disabled={sentChat}
                  style={{
                    padding: '12px 16px', borderRadius: 16, cursor: 'pointer',
                    background: sentChat ? 'rgba(16,185,129,0.2)' : 'rgba(255,255,255,0.08)',
                    border: '1px solid rgba(255,255,255,0.14)',
                    color: '#fff', fontWeight: 700, fontSize: 14,
                  }}>
                  {sentChat ? '✅ Yuborildi' : '📤 Chatga yuborish'}
                </button>
              </div>
            )}

            {/* Karaoke canvas + live score */}
            {karaokeOn && (
              <div style={{ position: 'relative' }}>
                <canvas ref={canvasRef}
                  style={{
                    width: '100%', height: 140, borderRadius: 16,
                    background: 'rgba(0,0,0,0.35)', border: '1px solid rgba(255,255,255,0.1)',
                  }} />
                {liveScore && (
                  <div style={{
                    position: 'absolute', top: 10, right: 10, ...glass,
                    padding: '6px 14px', fontWeight: 800, fontSize: 16, color: '#fff',
                  }}>
                    {liveScore.score.toFixed(1)} <span style={{ fontSize: 11, color: 'rgba(255,255,255,0.6)' }}>/ 10</span>
                  </div>
                )}
                <div style={{ display: 'flex', gap: 14, marginTop: 8, fontSize: 12, color: 'rgba(255,255,255,0.6)' }}>
                  <span><span style={{ color: RED }}>━</span> Original (10.0/10)</span>
                  <span><span style={{ color: EMERALD }}>━</span> Sizning ijro</span>
                </div>
              </div>
            )}

            {/* Lyrics */}
            <div>
              <div style={{ fontWeight: 700, fontSize: 14, color: '#fff', marginBottom: 8 }}>📜 Matn</div>
              {lyricsLoading ? (
                <div style={{ color: 'rgba(255,255,255,0.5)', fontSize: 13 }}>⏳ Yuklanmoqda...</div>
              ) : lyrics?.synced_lyrics ? (
                <div style={{
                  maxHeight: 220, overflowY: 'auto', padding: '12px 14px', borderRadius: 16,
                  background: 'rgba(0,0,0,0.25)', border: '1px solid rgba(255,255,255,0.08)',
                  fontSize: 14, lineHeight: 1.7, color: 'rgba(255,255,255,0.85)', whiteSpace: 'pre-wrap',
                }}>
                  {lyrics.synced_lyrics}
                </div>
              ) : lyrics?.plain_lyrics ? (
                <div style={{
                  maxHeight: 220, overflowY: 'auto', padding: '12px 14px', borderRadius: 16,
                  background: 'rgba(0,0,0,0.25)', border: '1px solid rgba(255,255,255,0.08)',
                  fontSize: 14, lineHeight: 1.7, color: 'rgba(255,255,255,0.85)', whiteSpace: 'pre-wrap',
                }}>
                  {lyrics.plain_lyrics}
                </div>
              ) : (
                <div style={{ color: 'rgba(255,255,255,0.5)', fontSize: 13 }}>Matn topilmadi</div>
              )}
            </div>
          </div>
        )}

        {/* Karaoke Result Card */}
        {result && track && (
          <div style={{
            ...glass, padding: 22, display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 12,
            background: 'linear-gradient(160deg, rgba(255,59,92,0.18), rgba(139,92,246,0.14))',
          }}>
            <div style={{ fontSize: 40 }}>{result.badge.icon}</div>
            <div style={{ fontWeight: 900, fontSize: 34, color: '#fff' }}>
              {result.score.toFixed(1)} <span style={{ fontSize: 16, color: 'rgba(255,255,255,0.5)' }}>/ 10</span>
            </div>
            <div style={{ fontSize: 13, color: 'rgba(255,255,255,0.55)' }}>
              Original etalon: <b style={{ color: RED }}>10.0 / 10</b>
            </div>
            <div style={{ fontSize: 15, fontWeight: 700, color: '#fff' }}>{result.badge.label}</div>
            <div style={{ display: 'flex', gap: 20, marginTop: 4 }}>
              <div style={{ textAlign: 'center' }}>
                <div style={{ fontSize: 20, fontWeight: 800, color: '#fff' }}>{result.pct}%</div>
                <div style={{ fontSize: 11, color: 'rgba(255,255,255,0.5)' }}>O'xshashlik</div>
              </div>
              <div style={{ textAlign: 'center' }}>
                <div style={{ fontSize: 20, fontWeight: 800, color: RED }}>{result.pitch.toFixed(1)}</div>
                <div style={{ fontSize: 11, color: 'rgba(255,255,255,0.5)' }}>Pitch / 10</div>
              </div>
              <div style={{ textAlign: 'center' }}>
                <div style={{ fontSize: 20, fontWeight: 800, color: EMERALD }}>{result.rhythm.toFixed(1)}</div>
                <div style={{ fontSize: 11, color: 'rgba(255,255,255,0.5)' }}>Ritm / 10</div>
              </div>
            </div>
            <div style={{ display: 'flex', gap: 8, marginTop: 6 }}>
              <button onClick={() => { setResult(null); setTrack(null); setResults([]) }}
                style={{
                  padding: '11px 18px', borderRadius: 16, cursor: 'pointer',
                  background: 'rgba(255,255,255,0.08)', border: '1px solid rgba(255,255,255,0.14)',
                  color: '#fff', fontWeight: 700, fontSize: 14,
                }}>
                🔄 Qayta
              </button>
              <button onClick={sendToChat} disabled={sentChat}
                style={{
                  padding: '11px 18px', borderRadius: 16, cursor: 'pointer',
                  background: 'linear-gradient(135deg,#6366f1,#8b5cf6)', border: 'none',
                  color: '#fff', fontWeight: 800, fontSize: 14,
                }}>
                {sentChat ? '✅ Yuborildi' : '📤 Natijani chatga yuborish'}
              </button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
