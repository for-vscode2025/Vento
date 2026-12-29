import { useEffect, useRef, useState } from 'react'

export default function DevilGame({ onExit }) {
  const iframeRef = useRef(null)
  const [isLoaded, setIsLoaded] = useState(false)

  useEffect(() => {
    const iframe = iframeRef.current
    if (!iframe) return

    const handleLoad = () => {
      setIsLoaded(true)
      // Forward Telegram initData to iframe localStorage for auth
      try {
        const initData = window.Telegram?.WebApp?.initData || localStorage.getItem('tg_init_data')
        if (initData && iframe.contentWindow) {
          iframe.contentWindow.localStorage.setItem('tg_init_data', initData)
        }
      } catch (e) {
        // Cross-origin or other error - ignore
      }
    }

    iframe.addEventListener('load', handleLoad)
    return () => iframe.removeEventListener('load', handleLoad)
  }, [])

  return (
    <div style={{
      width: '100vw',
      height: '100vh',
      background: '#000',
      position: 'relative',
      overflow: 'hidden',
    }}>
      <iframe
        ref={iframeRef}
        src="/devil/index.html"
        style={{
          width: '100%',
          height: '100%',
          border: 'none',
          display: 'block',
        }}
        allow="autoplay; fullscreen"
        allowFullScreen
      />

      {/* Loading overlay */}
      {!isLoaded && (
        <div style={{
          position: 'absolute',
          inset: 0,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          background: '#000',
          color: '#fff',
          fontSize: '18px',
        }}>
          Loading Devil Game...
        </div>
      )}

      {/* Exit button */}
      {onExit && (
        <button
          onClick={onExit}
          style={{
            position: 'absolute',
            top: '20px',
            right: '20px',
            padding: '10px 20px',
            background: 'rgba(0,0,0,0.5)',
            color: '#fff',
            border: 'none',
            borderRadius: '8px',
            cursor: 'pointer',
            zIndex: 10,
          }}
        >
          EXIT
        </button>
      )}
    </div>
  )
}
