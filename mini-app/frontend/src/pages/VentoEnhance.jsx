import { useState, useRef, useCallback } from 'react'
import { enhanceApi } from '../api'
import PageHeader from '../components/PageHeader'

const MODES = [
  { id: 'pro', label: '⚡ Fokus va Rang', desc: 'Umumiy yaxshilash + rang' },
  { id: 'hdr', label: '🎬 Cinema HDR', desc: 'Kinomatografik kontrast' },
  { id: 'ai_hd', label: '🧠 AI Ultra-HD', desc: '2x upscale (AI)' },
]

const glass = {
  background: 'rgba(255,255,255,0.08)',
  backdropFilter: 'blur(24px) saturate(160%)',
  WebkitBackdropFilter: 'blur(24px) saturate(160%)',
  border: '1px solid rgba(255,255,255,0.14)',
  borderRadius: '24px',
  boxShadow: '0 8px 32px rgba(0,0,0,0.25)',
}

export default function VentoEnhance() {
  const [file, setFile] = useState(null)
  const [previewUrl, setPreviewUrl] = useState(null)
  const [mode, setMode] = useState('pro')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null) // { url, meta }
  const [slider, setSlider] = useState(50)
  const [sendHd, setSendHd] = useState(false)
  const [sentHd, setSentHd] = useState(false)
  const fileInputRef = useRef(null)

  const pickFile = useCallback((f) => {
    if (!f) return
    if (!f.type.startsWith('image/')) { setError('Faqat rasm fayllar qabul qilinadi'); return }
    if (f.size > 10 * 1024 * 1024) { setError('Rasm 10MB dan katta'); return }
    setFile(f)
    setPreviewUrl(URL.createObjectURL(f))
    setResult(null)
    setError(null)
    setSentHd(false)
  }, [])

  const onDrop = useCallback((e) => {
    e.preventDefault()
    pickFile(e.dataTransfer?.files?.[0])
  }, [pickFile])

  const enhance = useCallback(async () => {
    if (!file) { setError('Avval rasm tanlang'); return }
    setLoading(true)
    setError(null)
    setResult(null)
    try {
      const { blob, meta } = await enhanceApi.run(file, mode, sendHd)
      setResult({ url: URL.createObjectURL(blob), meta, blob })
      if (sendHd) setSentHd(true)
    } catch (e) {
      setError(e?.message || 'VentoEnhance xatosi')
    } finally {
      setLoading(false)
    }
  }, [file, mode, sendHd])

  const download = useCallback(() => {
    if (!result) return
    const a = document.createElement('a')
    a.href = result.url
    a.download = `VentoEnhance_${mode}.jpg`
    a.click()
  }, [result, mode])

  return (
    <div style={{ padding: '16px', maxWidth: '560px', margin: '0 auto' }}>
      <PageHeader title="VentoEnhance" subtitle="AI foto yaxshilash" />

      {/* Uploader */}
      <div
        onClick={() => fileInputRef.current?.click()}
        onDrop={onDrop}
        onDragOver={e => e.preventDefault()}
        style={{
          ...glass, padding: '28px 20px', marginTop: '12px', textAlign: 'center', cursor: 'pointer',
          border: previewUrl ? '1px solid rgba(106,92,255,0.4)' : glass.border,
        }}
      >
        <input
          ref={fileInputRef}
          type="file"
          accept="image/*"
          style={{ display: 'none' }}
          onChange={e => pickFile(e.target.files?.[0])}
        />
        {previewUrl ? (
          <img src={previewUrl} alt="original" style={{ maxWidth: '100%', maxHeight: 220, borderRadius: 14, objectFit: 'contain' }} />
        ) : (
          <>
            <div style={{ fontSize: '40px', marginBottom: '8px' }}>✨</div>
            <div style={{ color: '#fff', fontWeight: 600 }}>Rasm tanlang yoki tashlang</div>
            <div style={{ color: 'rgba(255,255,255,0.5)', fontSize: '12px', marginTop: 4 }}>Maksimum 10MB · diskka saqlanmaydi</div>
          </>
        )}
      </div>

      {/* Mode selector */}
      <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', marginTop: '14px' }}>
        {MODES.map(m => (
          <button
            key={m.id}
            onClick={() => setMode(m.id)}
            style={{
              ...glass, padding: '14px 16px', textAlign: 'left', cursor: 'pointer',
              border: mode === m.id ? '1px solid rgba(155,107,255,0.7)' : glass.border,
              background: mode === m.id ? 'rgba(106,92,255,0.18)' : glass.background,
            }}
          >
            <div style={{ color: '#fff', fontWeight: 700, fontSize: '15px' }}>{m.label}</div>
            <div style={{ color: 'rgba(255,255,255,0.55)', fontSize: '12px' }}>{m.desc}</div>
          </button>
        ))}
      </div>

      {/* HD send toggle */}
      <label style={{ display: 'flex', alignItems: 'center', gap: '10px', marginTop: '14px', color: 'rgba(255,255,255,0.8)', fontSize: '14px', cursor: 'pointer' }}>
        <input type="checkbox" checked={sendHd} onChange={e => setSendHd(e.target.checked)} style={{ width: 18, height: 18 }} />
        🖼 Siqilmagan HD faylni Telegram chatingizga ham yuborish
      </label>

      <button
        onClick={enhance}
        disabled={loading || !file}
        style={{
          width: '100%', marginTop: '16px', padding: '16px', borderRadius: '18px', border: 'none',
          background: 'linear-gradient(135deg, #6a5cff, #9b6bff)', color: '#fff',
          fontSize: '16px', fontWeight: 700, cursor: 'pointer',
          boxShadow: '0 8px 24px rgba(106,92,255,0.4)',
          opacity: (loading || !file) ? 0.6 : 1,
        }}
      >
        {loading ? '⏳ Yaxshilanyapti...' : '✨ Yaxshilash'}
      </button>

      {error && (
        <div style={{ marginTop: '14px', padding: '10px 14px', borderRadius: '12px', background: 'rgba(255,80,80,0.15)', border: '1px solid rgba(255,80,80,0.3)', color: '#ffb4b4', fontSize: '14px' }}>
          {error}
        </div>
      )}
      {sentHd && !error && (
        <div style={{ marginTop: '14px', padding: '10px 14px', borderRadius: '12px', background: 'rgba(80,255,140,0.12)', border: '1px solid rgba(80,255,140,0.3)', color: '#a8ffc8', fontSize: '13px' }}>
          ✅ HD fayl Telegram chatingizga yuborildi
        </div>
      )}

      {/* Before / After slider */}
      {result && previewUrl && (
        <div style={{ ...glass, padding: '16px', marginTop: '18px' }}>
          <div style={{ color: 'rgba(255,255,255,0.7)', fontSize: '13px', marginBottom: '10px', display: 'flex', justifyContent: 'space-between' }}>
            <span>Before / After</span>
            <span>{result.meta.width}×{result.meta.height} · {result.meta.mode}</span>
          </div>
          <div style={{ position: 'relative', borderRadius: '16px', overflow: 'hidden', aspectRatio: '4/3', background: '#000' }}>
            <img src={result.url} alt="after" style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', objectFit: 'contain' }} />
            <div style={{ position: 'absolute', inset: 0, width: `${slider}%`, overflow: 'hidden' }}>
              <img src={previewUrl} alt="before" style={{ width: '100%', height: '100%', objectFit: 'contain', maxWidth: 'none' }} />
            </div>
            <div style={{ position: 'absolute', top: 0, bottom: 0, left: `${slider}%`, width: 3, background: '#fff', transform: 'translateX(-50%)', boxShadow: '0 0 12px rgba(255,255,255,0.6)' }} />
            <input
              type="range" min="0" max="100" value={slider}
              onChange={e => setSlider(parseInt(e.target.value, 10))}
              style={{ position: 'absolute', inset: 0, width: '100%', height: '100%', opacity: 0, cursor: 'ew-resize' }}
            />
            <span style={{ position: 'absolute', top: 8, left: 8, background: 'rgba(0,0,0,0.6)', color: '#fff', fontSize: '11px', padding: '3px 8px', borderRadius: 8 }}>Before</span>
            <span style={{ position: 'absolute', top: 8, right: 8, background: 'rgba(0,0,0,0.6)', color: '#fff', fontSize: '11px', padding: '3px 8px', borderRadius: 8 }}>After</span>
          </div>
          <div style={{ display: 'flex', gap: '10px', marginTop: '14px' }}>
            <button onClick={download} style={{ flex: 1, padding: '13px', borderRadius: '14px', border: 'none', background: 'rgba(255,255,255,0.12)', color: '#fff', fontSize: '14px', fontWeight: 600, cursor: 'pointer' }}>
              ⬇️ Yuklab olish
            </button>
            <button
              onClick={async () => { setSendHd(true); await enhance() }}
              disabled={loading}
              style={{ flex: 1, padding: '13px', borderRadius: '14px', border: 'none', background: 'linear-gradient(135deg, #6a5cff, #9b6bff)', color: '#fff', fontSize: '14px', fontWeight: 700, cursor: 'pointer', opacity: loading ? 0.6 : 1 }}
            >
              📤 Telegramga yuborish
            </button>
          </div>
        </div>
      )}
    </div>
  )
}
