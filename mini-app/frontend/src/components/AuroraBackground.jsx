import { useEffect, useRef, useState } from 'react'
import { THEMES, getTheme } from '../themes'

const VERT = `
attribute vec2 aPos;
void main(){ gl_Position = vec4(aPos, 0.0, 1.0); }
`

const FRAG = `
precision highp float;
uniform vec2 uRes;
uniform float uTime;
uniform vec3 uSky0, uSky1, uSky2;
uniform vec3 uC0, uC1, uC2;
uniform float uAurora;

float hash(vec2 p){ return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453); }
float noise(vec2 p){
  vec2 i = floor(p), f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash(i), hash(i + vec2(1,0)), f.x),
             mix(hash(i + vec2(0,1)), hash(i + vec2(1,1)), f.x), f.y);
}
float fbm(vec2 p){
  float v = 0.0, a = 0.5;
  for(int i = 0; i < 4; i++){ v += a * noise(p); p *= 2.03; a *= 0.5; }
  return v;
}

void main(){
  vec2 uv = gl_FragCoord.xy / uRes;
  float t = uTime * 0.12;

  // deep midnight starry sky
  vec3 col = mix(uSky0, uSky1, smoothstep(0.0, 0.62, uv.y));
  col = mix(col, uSky2, smoothstep(0.55, 1.0, uv.y));
  col += vec3(0.03, 0.045, 0.08) * fbm(uv * vec2(3.0, 1.6) + vec2(t * 0.05, 0.0));

  // twinkling pinpoint stars (upper 78% of sky)
  vec2 g = vec2(uv.x * uRes.x / uRes.y, uv.y) * 46.0;
  vec2 id = floor(g);
  vec2 f = fract(g) - 0.5;
  float h = hash(id);
  if (h > 0.80) {
    vec2 sp = vec2(hash(id + 7.0), hash(id + 13.0)) - 0.5;
    float d = length(f - sp * 0.8);
    float tw = 0.55 + 0.45 * sin(uTime * (1.0 + h * 3.0) + h * 40.0);
    float star = smoothstep(0.09, 0.0, d) * tw * (h - 0.80) * 6.0;
    col += vec3(0.92, 0.96, 1.0) * star * smoothstep(0.78, 0.30, uv.y);
  }

  // ---- Aurora Borealis light curtains ----
  // vertical billow domain-warp + striated rays
  float band = smoothstep(0.02, 0.20, uv.y) * smoothstep(0.66, 0.32, uv.y);
  vec2 wp = vec2(
    uv.x * 2.6 + fbm(vec2(uv.y * 2.0 - t * 2.6, uv.x * 1.2 + t * 0.9)) * 1.8,
    uv.y * 1.5 - t * 1.9
  );
  float n  = fbm(wp * vec2(1.5, 2.8));
  float rays = fbm(vec2(uv.x * 24.0 + n * 3.5 + t * 3.0, uv.y * 3.2 - t * 2.2));
  float curtain = smoothstep(0.32, 0.78, n) * (0.5 + 0.5 * rays) * band;

  // height gradient: emerald base -> teal -> violet-magenta upper shimmer
  vec3 acol = mix(uC0, uC1, smoothstep(0.12, 0.55, uv.y + n * 0.18));
  acol = mix(acol, uC2, smoothstep(0.48, 0.88, uv.y));
  float a = curtain * uAurora * (0.45 + 0.55 * n);
  col += acol * a * 1.35;
  col += uC0 * curtain * band * 0.30; // soft lower curtain glow

  gl_FragColor = vec4(col, 1.0);
}
`

function hexToRgb(hex) {
  const h = hex.replace('#', '')
  const n = parseInt(h.length === 3 ? h.split('').map(c => c + c).join('') : h, 16)
  return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255]
}
function rgbStrToVec(s) {
  const p = s.split(',').map(Number)
  return [p[0] / 255, p[1] / 255, p[2] / 255]
}

// Photorealistic WebGL Aurora Borealis sky + optional 2D fjord overlay
export default function AuroraBackground() {
  const glRef = useRef(null)
  const sceneRef = useRef(null)
  const themeRef = useRef(THEMES[getTheme()] || THEMES.winter)
  const [themeId, setThemeId] = useState(getTheme())
  const [, force] = useState(0)

  useEffect(() => {
    const onTheme = (e) => {
      themeRef.current = THEMES[e.detail] || THEMES.winter
      setThemeId(e.detail || 'winter')
      force(x => x + 1)
    }
    window.addEventListener('vento:theme', onTheme)
    return () => window.removeEventListener('vento:theme', onTheme)
  }, [])

  const isPhoto = themeId === 'winter'

  useEffect(() => {
    if (isPhoto) return // photographic backdrop handles winter theme
    const glCanvas = glRef.current
    const sceneCanvas = sceneRef.current
    if (!glCanvas) return

    let rafGL = 0, raf2D = 0
    let W = 0, H = 0, dpr = 1
    let running = true
    let glOK = false
    let prog = null, uni = {}
    let gl = null

    // ---------- WebGL aurora shader ----------
    const initGL = () => {
      gl = glCanvas.getContext('webgl', { alpha: false, antialias: false, powerPreference: 'low-power' })
        || glCanvas.getContext('experimental-webgl', { alpha: false })
      if (!gl) return false
      const sh = (type, src) => {
        const s = gl.createShader(type)
        gl.shaderSource(s, src)
        gl.compileShader(s)
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) return null
        return s
      }
      const vs = sh(gl.VERTEX_SHADER, VERT)
      const fs = sh(gl.FRAGMENT_SHADER, FRAG)
      if (!vs || !fs) return false
      prog = gl.createProgram()
      gl.attachShader(prog, vs)
      gl.attachShader(prog, fs)
      gl.linkProgram(prog)
      if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) return false
      gl.useProgram(prog)
      const buf = gl.createBuffer()
      gl.bindBuffer(gl.ARRAY_BUFFER, buf)
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW)
      const loc = gl.getAttribLocation(prog, 'aPos')
      gl.enableVertexAttribArray(loc)
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0)
      ;['uRes', 'uTime', 'uSky0', 'uSky1', 'uSky2', 'uC0', 'uC1', 'uC2', 'uAurora'].forEach(n => {
        uni[n] = gl.getUniformLocation(prog, n)
      })
      return true
    }

    // ---------- 2D fjord scene (mountains + icy water) ----------
    const ctx2d = sceneCanvas ? sceneCanvas.getContext('2d', { alpha: true }) : null
    let ridgeFar = [], ridgeNear = [], stars2d = []

    const resize = () => {
      dpr = Math.min(window.devicePixelRatio || 1, 1.5)
      W = window.innerWidth
      H = window.innerHeight
      for (const c of [glCanvas, sceneCanvas]) {
        if (!c) continue
        c.width = W * dpr
        c.height = H * dpr
        c.style.width = W + 'px'
        c.style.height = H + 'px'
      }
      if (gl) gl.viewport(0, 0, glCanvas.width, glCanvas.height)
      if (ctx2d) ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0)

      const mkRidge = (baseY, amp, seed) => {
        const pts = []
        const n = 14
        for (let i = 0; i <= n; i++) {
          const x = (i / n) * (W + 80) - 40
          const y = baseY - Math.abs(Math.sin(i * 1.7 + seed) * amp + Math.sin(i * 0.9 + seed * 2) * amp * 0.5)
          pts.push([x, y])
        }
        return pts
      }
      ridgeFar = mkRidge(H * 0.78, H * 0.10, 1.3)
      ridgeNear = mkRidge(H * 0.86, H * 0.14, 4.1)
      stars2d = Array.from({ length: Math.floor((W * H) / 12000) }, () => ({
        x: Math.random() * W, y: Math.random() * H * 0.6,
        r: Math.random() * 1.1 + 0.3, tw: Math.random() * Math.PI * 2, sp: 0.4 + Math.random(),
      }))
    }

    const drawRidge = (ctx, pts, color, snowColor) => {
      ctx.beginPath()
      ctx.moveTo(pts[0][0], H)
      for (const [x, y] of pts) ctx.lineTo(x, y)
      ctx.lineTo(pts[pts.length - 1][0], H)
      ctx.closePath()
      ctx.fillStyle = color
      ctx.fill()
      ctx.fillStyle = snowColor
      for (let i = 1; i < pts.length - 1; i++) {
        const [x, y] = pts[i]
        const isPeak = pts[i][1] < pts[i - 1][1] && pts[i][1] < pts[i + 1][1]
        if (isPeak && pts[i][1] < H * 0.8) {
          ctx.beginPath()
          ctx.moveTo(x - 14, y + 8)
          ctx.lineTo(x, y - 4)
          ctx.lineTo(x + 14, y + 8)
          ctx.closePath()
          ctx.fill()
        }
      }
    }

    const drawFjord = (time, colors) => {
      if (!ctx2d || !sceneCanvas) return
      const theme = themeRef.current
      if (theme.scene !== 'fjord') {
        ctx2d.clearRect(0, 0, W, H)
        return
      }
      const ctx = ctx2d
      const horizon = H * 0.80
      drawRidge(ctx, ridgeFar, 'rgba(10,22,38,0.85)', 'rgba(203,225,255,0.5)')
      drawRidge(ctx, ridgeNear, 'rgba(6,14,26,0.95)', 'rgba(226,240,255,0.75)')

      const water = ctx.createLinearGradient(0, horizon, 0, H)
      water.addColorStop(0, 'rgba(14,30,52,0.9)')
      water.addColorStop(0.4, 'rgba(8,18,36,0.95)')
      water.addColorStop(1, 'rgba(3,8,20,1)')
      ctx.fillStyle = water
      ctx.fillRect(0, horizon, W, H - horizon)

      ctx.globalCompositeOperation = 'lighter'
      const bands = [
        { color: colors[0], baseY: 0.14, freq: 0.004, speed: 0.35, width: 0.18, alpha: 0.18 },
        { color: colors[1], baseY: 0.22, freq: 0.003, speed: 0.22, width: 0.22, alpha: 0.14 },
        { color: colors[2], baseY: 0.11, freq: 0.005, speed: 0.45, width: 0.14, alpha: 0.13 },
      ]
      for (let b = 0; b < bands.length; b++) {
        const band = bands[b]
        const yBase = horizon + (b + 1) * 14
        ctx.beginPath()
        const step = 18
        for (let x = -step; x <= W + step; x += step) {
          const y = yBase + Math.sin(x * band.freq * 0.8 + time * band.speed * 1.4 + b * 2) * 6 +
            Math.sin(x * 0.02 + time * band.speed * 2 + b) * 3
          if (x === -step) ctx.moveTo(x, y); else ctx.lineTo(x, y)
        }
        for (let x = W + step; x >= -step; x -= step) {
          ctx.lineTo(x, yBase + 10 + Math.sin(x * band.freq * 0.7 + time * band.speed + b) * 5)
        }
        ctx.closePath()
        ctx.fillStyle = `rgba(${band.color}, ${band.alpha * 0.35})`
        ctx.fill()
      }
      ctx.globalCompositeOperation = 'source-over'
      for (let i = 0; i < 26; i++) {
        const y = horizon + 6 + ((i * 37) % Math.max(10, H - horizon - 10))
        const x = (i * 173) % W
        const len = 20 + (i * 29) % 90
        ctx.strokeStyle = `rgba(190,225,255,${0.05 + (i % 5) * 0.03})`
        ctx.lineWidth = 1
        ctx.beginPath()
        ctx.moveTo(x, y)
        ctx.lineTo(x + len, y)
        ctx.stroke()
      }
    }

    // ---------- 2D fallback (no WebGL): sky + bands + stars + fjord ----------
    const fallbackCtx = sceneCanvas ? ctx2d : null
    const drawFallback = (time) => {
      const theme = themeRef.current
      const ctx = fallbackCtx
      const sky = ctx.createLinearGradient(0, 0, 0, H)
      sky.addColorStop(0, theme.sky[0])
      sky.addColorStop(0.55, theme.sky[1])
      sky.addColorStop(1, theme.sky[2])
      ctx.fillStyle = sky
      ctx.fillRect(0, 0, W, H)

      const colors = theme.aurora
      const BANDS = [
        { color: colors[0], baseY: 0.14, amp: 55, freq: 0.004, speed: 0.35, width: 0.18, alpha: 0.18 },
        { color: colors[1], baseY: 0.22, amp: 75, freq: 0.003, speed: 0.22, width: 0.22, alpha: 0.14 },
        { color: colors[2], baseY: 0.11, amp: 45, freq: 0.005, speed: 0.45, width: 0.14, alpha: 0.13 },
        { color: colors[0], baseY: 0.28, amp: 85, freq: 0.0025, speed: 0.18, width: 0.26, alpha: 0.11 },
      ]
      ctx.globalCompositeOperation = 'lighter'
      for (const b of BANDS) {
        const yBase = H * b.baseY
        ctx.beginPath()
        const step = 14
        for (let x = -step; x <= W + step; x += step) {
          const y = yBase +
            Math.sin(x * b.freq + time * b.speed) * b.amp +
            Math.sin(x * b.freq * 2.7 + time * b.speed * 1.6 + 1.3) * b.amp * 0.45 +
            Math.sin(x * b.freq * 0.6 - time * b.speed * 0.7) * b.amp * 0.6
          if (x === -step) ctx.moveTo(x, y); else ctx.lineTo(x, y)
        }
        for (let x = W + step; x >= -step; x -= step) {
          ctx.lineTo(x, yBase + H * b.width +
            Math.sin(x * b.freq + time * b.speed + 0.8) * b.amp * 0.8 +
            Math.sin(x * b.freq * 2.1 + time * b.speed * 1.3 + 2.1) * b.amp * 0.4)
        }
        ctx.closePath()
        const g = ctx.createLinearGradient(0, yBase - b.amp, 0, yBase + H * b.width + b.amp)
        g.addColorStop(0, `rgba(${b.color}, 0)`)
        g.addColorStop(0.35, `rgba(${b.color}, ${b.alpha})`)
        g.addColorStop(0.7, `rgba(${b.color}, ${b.alpha * 0.5})`)
        g.addColorStop(1, `rgba(${b.color}, 0)`)
        ctx.fillStyle = g
        ctx.fill()
      }
      ctx.globalCompositeOperation = 'source-over'
      for (const s of stars2d) {
        ctx.globalAlpha = (0.35 + 0.65 * (0.5 + 0.5 * Math.sin(time * s.sp + s.tw))) * 0.8
        ctx.fillStyle = '#dbeafe'
        ctx.beginPath()
        ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2)
        ctx.fill()
      }
      ctx.globalAlpha = 1
      drawFjord(time, colors)
    }

    const themeUniforms = () => {
      const theme = themeRef.current
      return {
        sky: theme.sky.map(hexToRgb),
        aurora: theme.aurora.map(rgbStrToVec),
        strength: theme.scene === 'fjord' ? 1.0 : 0.6,
      }
    }

    const drawGL = (ms) => {
      if (!running) return
      const t = themeRef.current
      const u = themeUniforms()
      gl.uniform2f(uni.uRes, glCanvas.width, glCanvas.height)
      gl.uniform1f(uni.uTime, ms * 0.001)
      gl.uniform3fv(uni.uSky0, u.sky[0])
      gl.uniform3fv(uni.uSky1, u.sky[1])
      gl.uniform3fv(uni.uSky2, u.sky[2])
      gl.uniform3fv(uni.uC0, u.aurora[0])
      gl.uniform3fv(uni.uC1, u.aurora[1])
      gl.uniform3fv(uni.uC2, u.aurora[2])
      gl.uniform1f(uni.uAurora, u.strength)
      gl.drawArrays(gl.TRIANGLES, 0, 3)
      if (t.scene === 'fjord') drawFjord(ms * 0.001, t.aurora)
      rafGL = requestAnimationFrame(drawGL)
    }

    const draw2D = (ms) => {
      if (!running) return
      drawFallback(ms * 0.001)
      raf2D = requestAnimationFrame(draw2D)
    }

    const onVis = () => {
      if (document.hidden) {
        running = false
        cancelAnimationFrame(rafGL)
        cancelAnimationFrame(raf2D)
      } else if (!running) {
        running = true
        if (glOK) rafGL = requestAnimationFrame(drawGL)
        else raf2D = requestAnimationFrame(draw2D)
      }
    }

    glOK = initGL()
    if (!glOK && sceneCanvas) {
      sceneCanvas.style.zIndex = '0'
    } else if (glOK && sceneCanvas) {
      // scene canvas only used for fjord overlay (transparent)
      sceneCanvas.style.zIndex = '1'
    }
    resize()
    window.addEventListener('resize', resize)
    document.addEventListener('visibilitychange', onVis)
    if (glOK) rafGL = requestAnimationFrame(drawGL)
    else raf2D = requestAnimationFrame(draw2D)

    return () => {
      running = false
      cancelAnimationFrame(rafGL)
      cancelAnimationFrame(raf2D)
      window.removeEventListener('resize', resize)
      document.removeEventListener('visibilitychange', onVis)
      if (gl) {
        try { gl.getExtension('WEBGL_lose_context')?.loseContext() } catch {}
      }
    }
  }, [isPhoto])

  if (isPhoto) {
    return <div className="aurora-photo" aria-hidden="true" />
  }

  return (
    <>
      <canvas ref={glRef} className="aurora-canvas" aria-hidden="true" />
      <canvas ref={sceneRef} className="aurora-canvas aurora-scene" aria-hidden="true" />
    </>
  )
}
