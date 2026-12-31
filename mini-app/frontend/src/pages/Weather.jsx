import { useState, useEffect, useCallback } from 'react'
import PageHeader from '../components/PageHeader'

const CITIES = [
  { name: 'Toshkent', lat: 41.2995, lon: 69.2401 },
  { name: "Samarqand", lat: 39.6542, lon: 66.9597 },
  { name: "Buxoro", lat: 39.7681, lon: 64.4556 },
  { name: "Farg'ona", lat: 40.3864, lon: 71.7864 },
  { name: 'Andijon', lat: 40.7821, lon: 72.3442 },
  { name: 'Namangan', lat: 40.9983, lon: 71.6726 },
  { name: 'Nukus', lat: 42.4611, lon: 59.6167 },
  { name: "Qarshi", lat: 38.8610, lon: 65.7923 },
  { name: 'Jizzax', lat: 40.1158, lon: 67.8422 },
  { name: 'Urganch', lat: 41.5500, lon: 60.6333 },
  { name: 'Termiz', lat: 37.2242, lon: 67.2783 },
  { name: 'Navoiy', lat: 40.0844, lon: 65.3792 },
]

const WMO = {
  0: 'Ochiq osmon', 1: 'Asosan ochiq', 2: 'Qisman bulutli', 3: 'Bulutli',
  45: 'Tuman', 48: 'Qirov tuman',
  51: 'Mayin yomg\'ir', 53: 'Yomg\'ir', 55: 'Kuchli yomg\'ir',
  61: 'Yomg\'ir', 63: 'Kuchli yomg\'ir', 65: 'Juda kuchli yomg\'ir',
  71: 'Qor', 73: 'Kuchli qor', 75: 'Juda kuchli qor',
  80: 'Yomg\'ir tomchilari', 81: 'Kuchli yomg\'ir tomchilari', 82: 'Juda kuchli yomg\'ir tomchilari',
  95: 'Momaqaldiroq', 96: 'Momaqaldiroq + qor', 99: 'Kuchli momaqaldiroq + qor',
}

function wmoIcon(code, isDay = true) {
  if (code === 0) return isDay ? '☀️' : '🌙'
  if (code <= 2) return isDay ? '⛅' : '☁️'
  if (code === 3) return '☁️'
  if (code <= 48) return '🌫'
  if (code <= 57) return '🌦'
  if (code <= 67) return '🌧'
  if (code <= 77) return '🌨'
  if (code <= 82) return '🌦'
  return '⛈'
}

const DAYS_UZ = ['Yakshanba', 'Dushanba', 'Seshanba', 'Chorshanba', 'Payshanba', 'Juma', 'Shanba']

export default function Weather() {
  const [city, setCity] = useState(CITIES[0])
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)

  const load = useCallback((c) => {
    setLoading(true); setError(null)
    const url = `https://api.open-meteo.com/v1/forecast?latitude=${c.lat}&longitude=${c.lon}` +
      `&current=temperature_2m,relative_humidity_2m,apparent_temperature,is_day,weather_code,wind_speed_10m` +
      `&daily=weather_code,temperature_2m_max,temperature_2m_min&timezone=auto&forecast_days=7`
    fetch(url)
      .then(r => { if (!r.ok) throw new Error('Ob-havo API xatosi'); return r.json() })
      .then(setData)
      .catch(e => setError(e.message))
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => { load(city) }, [city, load])

  const cur = data?.current
  const daily = data?.daily

  return (
    <div className="page">
      <PageHeader icon="🌤" title="Ob-havo" subtitle="O'zbekiston shaharlari — Open-Meteo" />

      <div className="tab-row" style={{ flexWrap: 'wrap', maxHeight: 120, overflowY: 'auto' }}>
        {CITIES.map(c => (
          <button
            key={c.name}
            className={`tab-btn ${city.name === c.name ? 'active' : ''}`}
            style={{ flex: '0 0 auto', padding: '8px 12px', fontSize: 12 }}
            onClick={() => setCity(c)}
          >
            {c.name}
          </button>
        ))}
      </div>

      {loading && <div className="loading-screen" style={{ height: '40vh' }}><div className="spinner" /></div>}
      {error && (
        <div className="glass" style={{ padding: 16, textAlign: 'center' }}>
          <div style={{ marginBottom: 10 }}>⚠️ {error}</div>
          <button className="btn btn-primary" style={{ width: 'auto', padding: '10px 20px' }} onClick={() => load(city)}>🔄 Qayta urinish</button>
        </div>
      )}

      {!loading && !error && cur && (
        <>
          <div className="glass snow-target" style={{ padding: 22, textAlign: 'center', marginBottom: 16 }}>
            <div style={{ fontSize: 15, fontWeight: 700 }}>{city.name}</div>
            <div style={{ fontSize: 64, lineHeight: 1.1, margin: '8px 0' }}>{wmoIcon(cur.weather_code, cur.is_day === 1)}</div>
            <div style={{ fontSize: 44, fontWeight: 800, fontVariantNumeric: 'tabular-nums' }}>{Math.round(cur.temperature_2m)}°</div>
            <div style={{ color: 'var(--text-muted)', fontSize: 13 }}>{WMO[cur.weather_code] || 'Noma\'lum'}</div>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginTop: 4 }}>
              His qilinadi: {Math.round(cur.apparent_temperature)}°
            </div>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(3, 1fr)', gap: 8, marginTop: 16 }}>
              <div className="stat-pill"><span className="sp-val">{cur.relative_humidity_2m}%</span><span className="sp-lbl">Namlik</span></div>
              <div className="stat-pill"><span className="sp-val">{Math.round(cur.wind_speed_10m)}</span><span className="sp-lbl">Shamol (km/s)</span></div>
              <div className="stat-pill"><span className="sp-val">{cur.is_day === 1 ? '☀️' : '🌙'}</span><span className="sp-lbl">{cur.is_day === 1 ? 'Kunduzi' : 'Tungi'}</span></div>
            </div>
          </div>

          {daily && (
            <div className="glass snow-target" style={{ padding: 16 }}>
              <div style={{ fontWeight: 700, fontSize: 14, marginBottom: 10 }}>7 kunlik prognoz</div>
              {daily.time.map((t, i) => {
                const d = new Date(t + 'T12:00:00')
                return (
                  <div key={t} className="list-item" style={{ padding: '10px 0' }}>
                    <div style={{ width: 90, fontSize: 13, fontWeight: 600 }}>
                      {i === 0 ? 'Bugun' : DAYS_UZ[d.getDay()]}
                    </div>
                    <div style={{ fontSize: 20 }}>{wmoIcon(daily.weather_code[i], true)}</div>
                    <div style={{ flex: 1, textAlign: 'right', fontSize: 13, fontVariantNumeric: 'tabular-nums' }}>
                      <span style={{ fontWeight: 700 }}>{Math.round(daily.temperature_2m_max[i])}°</span>
                      <span style={{ color: 'var(--text-muted)', marginLeft: 8 }}>{Math.round(daily.temperature_2m_min[i])}°</span>
                    </div>
                  </div>
                )
              })}
            </div>
          )}
        </>
      )}
    </div>
  )
}
