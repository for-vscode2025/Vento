import { useEffect, useRef } from 'react'

const STORAGE_KEY = 'vento_snow'
const MAX_DRIFT = 8 // px snow cap height
const WIND_RADIUS = 140 // px pointer influence
const SHED_REGROW_MS = 8000

function loadPref() {
  try {
    const v = localStorage.getItem(STORAGE_KEY)
    return v === null ? true : v === '1'
  } catch {
    return true
  }
}

// Interactive snowfall: pointer wind field, accumulation, swipe/click shedding
export default function SnowCanvas() {
  const canvasRef = useRef(null)
  const enabledRef = useRef(loadPref())
  const flakesRef = useRef([])
  const burstRef = useRef([])
  const targetsRef = useRef([])
  const capsRef = useRef(new Map()) // el -> { h, shedUntil }
  const lobesMapRef = useRef(new WeakMap()) // el -> lobe profile
  const pointerRef = useRef({ x: -9999, y: -9999, vx: 0, vy: 0, active: false })

  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas) return
    const ctx = canvas.getContext('2d')
    let raf = 0
    let W = 0, H = 0, dpr = 1
    let running = true
    let lastScan = 0
    let mode = enabledRef.current ? 'on' : 'off' // 'on' | 'clearing' | 'off'
    let gust = 0
    let sweepY = 0

    const emitState = () => {
      window.dispatchEvent(new CustomEvent('vento:snow-state', { detail: enabledRef.current }))
    }

    const resize = () => {
      dpr = Math.min(window.devicePixelRatio || 1, 2)
      W = window.innerWidth
      H = window.innerHeight
      canvas.width = W * dpr
      canvas.height = H * dpr
      canvas.style.width = W + 'px'
      canvas.style.height = H + 'px'
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
      const count = Math.min(160, Math.floor((W * H) / 9000))
      flakesRef.current = Array.from({ length: count }, () => spawn(true))
    }

    const spawn = (anywhere = false) => ({
      x: Math.random() * (W || 400),
      y: anywhere ? Math.random() * (H || 800) : -10 - Math.random() * 170,
      r: 1 + Math.random() * 2.4,
      vy: 0.35 + Math.random() * 0.9,
      vx: (Math.random() - 0.5) * 0.4,
      phase: Math.random() * Math.PI * 2,
      sway: 0.4 + Math.random() * 0.8,
      alpha: 0.45 + Math.random() * 0.5,
    })

    const spawnBurst = (x, y, dirX, dirY, speed) => {
      const n = 25 + Math.floor(Math.random() * 16) // 25-40
      const arr = burstRef.current
      for (let i = 0; i < n; i++) {
        const spread = (Math.random() - 0.5) * 6
        arr.push({
          x: x + (Math.random() - 0.5) * 30,
          y: y + (Math.random() - 0.5) * 6,
          vx: dirX * speed * (0.4 + Math.random() * 0.9) + spread,
          vy: dirY * speed * (0.3 + Math.random() * 0.6) - Math.random() * 2.5,
          r: 1 + Math.random() * 2.2,
          life: 1,
          decay: 0.008 + Math.random() * 0.012,
          phase: Math.random() * Math.PI * 2,
        })
      }
      if (arr.length > 600) arr.splice(0, arr.length - 600)
    }

    const scanTargets = () => {
      const els = document.querySelectorAll('.snow-target')
      const rects = []
      for (const el of els) {
        const r = el.getBoundingClientRect()
        if (r.width > 20 && r.height > 10 && r.bottom > 0 && r.top < H) {
          rects.push({ el, left: r.left, right: r.right, top: r.top })
        }
      }
      targetsRef.current = rects
      // drop caps for removed elements
      for (const key of capsRef.current.keys()) {
        if (![...els].includes(key)) capsRef.current.delete(key)
      }
    }

    const getCap = (el) => {
      let c = capsRef.current.get(el)
      if (!c) {
        c = { h: 0, shedUntil: 0 }
        capsRef.current.set(el, c)
      }
      return c
    }

    const getLobes = (el) => {
      let l = lobesMapRef.current.get(el)
      if (!l) {
        const n = 4 + Math.floor(Math.random() * 2)
        l = Array.from({ length: n }, () => ({
          cx: 0.12 + Math.random() * 0.76,
          w: 0.10 + Math.random() * 0.14,
          a: 0.55 + Math.random() * 0.45,
        }))
        lobesMapRef.current.set(el, l)
      }
      return l
    }

    const shedTarget = (el, dirX = 0, dirY = 0, speed = 0) => {
      const c = getCap(el)
      c.h = 0
      c.shedUntil = performance.now() + SHED_REGROW_MS
      const r = el.getBoundingClientRect()
      if (r.width > 0) {
        spawnBurst(r.left + r.width / 2, r.top + 2, dirX, dirY, speed)
      }
    }

    // Organic snowdrift silhouette: undulating mounds tapering to zero at both ends
    const driftProfile = (u, lobes) => {
      // edge taper so nothing floats over rounded corners
      const taper = Math.min(1, u / 0.10, (1 - u) / 0.10)
      if (taper <= 0) return 0
      let v = 0
      for (const l of lobes) {
        const d = (u - l.cx) / l.w
        v += l.a * Math.exp(-d * d)
      }
      return Math.min(1, v) * taper
    }

    const drawDrift = (tg, cap) => {
      const x0 = tg.left + 16
      const x1 = tg.right - 16
      const w = x1 - x0
      if (w < 30) return
      const lobes = getLobes(tg.el)
      const hMax = Math.min(cap.h, 10)
      const top = tg.top
      const SAMPLES = 28

      const ptAt = (i) => {
        const u = i / (SAMPLES - 1)
        const prof = driftProfile(u, lobes)
        return [x0 + u * w, top - prof * hMax]
      }

      // icy-blue underside shadow (offset +2px, soft)
      ctx.save()
      ctx.beginPath()
      ctx.moveTo(x0, top + 2)
      for (let i = 0; i < SAMPLES; i++) {
        const [x, y] = ptAt(i)
        ctx.lineTo(x, y + 2)
      }
      ctx.lineTo(x1, top + 2)
      ctx.closePath()
      const sh = ctx.createLinearGradient(0, top, 0, top + hMax * 1.8)
      sh.addColorStop(0, 'rgba(147,197,253,0.45)')
      sh.addColorStop(1, 'rgba(147,197,253,0)')
      ctx.fillStyle = sh
      ctx.fill()
      ctx.restore()

      // main snow body
      ctx.beginPath()
      ctx.moveTo(x0, top)
      for (let i = 0; i < SAMPLES; i++) {
        const [x, y] = ptAt(i)
        ctx.lineTo(x, y)
      }
      ctx.lineTo(x1, top)
      ctx.closePath()
      const g = ctx.createLinearGradient(0, top - hMax, 0, top + 1)
      g.addColorStop(0, '#ffffff')
      g.addColorStop(0.55, '#eef6ff')
      g.addColorStop(1, '#d8ecfd')
      ctx.fillStyle = g
      ctx.fill()

      // crisp white highlight ridge along the crest
      ctx.beginPath()
      for (let i = 0; i < SAMPLES; i++) {
        const [x, y] = ptAt(i)
        if (i === 0) ctx.moveTo(x, y - 0.5)
        else ctx.lineTo(x, y - 0.5)
      }
      ctx.strokeStyle = 'rgba(255,255,255,0.9)'
      ctx.lineWidth = 1
      ctx.stroke()
    }

    // pointer wind tracking
    const updatePointer = (x, y) => {
      const p = pointerRef.current
      const now = performance.now()
      const dt = Math.max(8, now - (p.t || now - 16))
      const ivx = ((x - p.x) / dt) * 16
      const ivy = ((y - p.y) / dt) * 16
      // smooth velocity
      p.vx = p.vx * 0.6 + ivx * 0.4
      p.vy = p.vy * 0.6 + ivy * 0.4
      p.x = x
      p.y = y
      p.t = now
      p.active = true
    }

    const onPointerMove = (e) => {
      if (!enabledRef.current) return
      updatePointer(e.clientX, e.clientY)
      // swipe across a card's top snowdrift -> shed it
      const p = pointerRef.current
      const speed = Math.hypot(p.vx, p.vy)
      if (speed > 2.2) {
        for (const tg of targetsRef.current) {
          if (p.y >= tg.top - 14 && p.y <= tg.top + 10 && p.x >= tg.left && p.x <= tg.right) {
            const cap = getCap(tg.el)
            if (cap.h > 0.5 || performance.now() > cap.shedUntil) {
              shedTarget(tg.el, p.vx / speed, p.vy / speed, Math.min(9, speed * 0.35))
            }
            break
          }
        }
      }
    }
    const onPointerDown = (e) => {
      if (!enabledRef.current) return
      const el = e.target.closest?.('.snow-target')
      if (el) {
        const p = pointerRef.current
        shedTarget(el, p.vx * 0.1, -0.6, 4 + Math.random() * 2)
      }
      updatePointer(e.clientX, e.clientY)
    }
    const onTouchMove = (e) => {
      if (!enabledRef.current) return
      const t = e.touches[0]
      if (t) {
        e.preventDefault?.()
        onPointerMove({ clientX: t.clientX, clientY: t.clientY })
      }
    }
    const onTouchStart = (e) => {
      if (!enabledRef.current) return
      const t = e.touches[0]
      if (t) {
        const el = document.elementFromPoint(t.clientX, t.clientY)?.closest?.('.snow-target')
        if (el) shedTarget(el, 0, -0.6, 5)
        updatePointer(t.clientX, t.clientY)
      }
    }

    const absorb = (flake, target, now) => {
      const cap = getCap(target.el)
      if (now < cap.shedUntil) return // shed — no regrowth yet
      cap.h = Math.min(MAX_DRIFT, cap.h + 0.12 + Math.random() * 0.2)
    }

    const drawFlake = (f, alphaMul = 1) => {
      ctx.globalAlpha = f.alpha * alphaMul
      ctx.fillStyle = '#f0f9ff'
      ctx.beginPath()
      ctx.arc(f.x, f.y, f.r, 0, Math.PI * 2)
      ctx.fill()
    }

    const tick = (t) => {
      if (!running) return
      if (mode === 'off') { raf = 0; return }

      if (t - lastScan > 140) {
        lastScan = t
        scanTargets()
      }

      ctx.clearRect(0, 0, W, H)
      const flakes = flakesRef.current
      const time = t * 0.001
      const p = pointerRef.current
      const ptrActive = p.active && Math.hypot(p.vx, p.vy) > 0.3

      if (mode === 'clearing') {
        // cinematic wind-swept fade-out
        gust = Math.min(1, gust + 0.008)
        sweepY += H / 260 // ~4.3s top->bottom sweep
        const windA = gust * 0.6

        // remaining flakes blow off to the right — no respawning
        for (let i = flakes.length - 1; i >= 0; i--) {
          const f = flakes[i]
          f.vx += windA + Math.sin(time * 2 + f.phase) * 0.14 * gust
          f.vy += -0.015 * gust + Math.cos(time * 1.7 + f.phase) * 0.06 * gust + 0.02
          f.vx *= 0.99
          f.x += f.vx + Math.sin(time * f.sway + f.phase) * 0.25
          f.y += f.vy
          if (f.x > W + 30 || f.y < -30 || f.y > H + 30) {
            flakes.splice(i, 1)
            continue
          }
          drawFlake(f, gust)
        }

        // top-to-bottom drift blow-off: shrink caps as sweepY passes + emit particles
        for (const tg of targetsRef.current) {
          const cap = capsRef.current.get(tg.el)
          if (!cap) continue
          if (tg.top <= sweepY && cap.h > 0.05) {
            cap.h = Math.max(0, cap.h - 0.6)
            for (let k = 0; k < 2; k++) {
              burstRef.current.push({
                x: tg.left + 16 + Math.random() * Math.max(10, tg.right - tg.left - 32),
                y: tg.top - Math.random() * Math.max(1, cap.h),
                vx: 2 + Math.random() * 4 + windA * 5,
                vy: -0.5 - Math.random() * 1.5,
                r: 0.8 + Math.random() * 1.4,
                life: 1,
                decay: 0.01 + Math.random() * 0.015,
                phase: Math.random() * Math.PI * 2,
              })
            }
          }
        }

        // shared burst physics
        const bursts = burstRef.current
        for (let i = bursts.length - 1; i >= 0; i--) {
          const b = bursts[i]
          b.vy += 0.22
          b.vx = b.vx * 0.985 + windA * 0.15
          b.x += b.vx + Math.sin(time * 3 + b.phase) * 0.3
          b.y += b.vy
          b.life -= b.decay
          if (b.life <= 0 || b.x > W + 30 || b.y > H + 20) {
            bursts.splice(i, 1)
            continue
          }
          ctx.globalAlpha = Math.max(0, b.life) * 0.9
          ctx.fillStyle = '#f0f9ff'
          ctx.beginPath()
          ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2)
          ctx.fill()
        }
        ctx.globalAlpha = 1

        // organic drifts still rendered while shrinking
        for (const tg of targetsRef.current) {
          const cap = capsRef.current.get(tg.el)
          if (cap && cap.h > 0.15) drawDrift(tg, cap)
        }

        const capsLeft = [...capsRef.current.values()].some(c => c.h > 0.15)
        if (flakes.length === 0 && bursts.length === 0 && !capsLeft && sweepY >= H) {
          mode = 'off'
          ctx.clearRect(0, 0, W, H)
          raf = 0 // fully idle — 0% CPU/GPU until toggled ON
          return
        }
        raf = requestAnimationFrame(tick)
        return
      }

      // ---- mode 'on': ambient snowfall with wind field ----
      for (let i = 0; i < flakes.length; i++) {
        const f = flakes[i]

        if (ptrActive) {
          const dx = f.x - p.x
          const dy = f.y - p.y
          const d2 = dx * dx + dy * dy
          if (d2 < WIND_RADIUS * WIND_RADIUS) {
            const d = Math.sqrt(d2) || 1
            const infl = (1 - d / WIND_RADIUS) * 0.09
            f.vx += p.vx * infl
            f.vy += p.vy * infl * 0.6
          }
        }
        f.vx *= 0.965
        f.vy += (f.vy < 0.4 ? 0.012 : 0)
        f.vy = Math.min(f.vy, 2.4)

        f.y += f.vy
        f.x += f.vx + Math.sin(time * f.sway + f.phase) * 0.35

        if (f.y > H + 12 || f.x < -20 || f.x > W + 20) {
          flakes[i] = spawn()
          continue
        }

        const bottom = f.y + f.r
        for (const tg of targetsRef.current) {
          if (
            bottom >= tg.top &&
            f.y - f.r <= tg.top + 6 &&
            f.x >= tg.left - 3 &&
            f.x <= tg.right + 3 &&
            tg.top > 0
          ) {
            absorb(f, tg, t)
            flakes[i] = spawn()
            break
          }
        }
        if (flakes[i] !== f) continue

        drawFlake(f)
      }

      // ---- shed burst particles (gravity + fade) ----
      const bursts = burstRef.current
      for (let i = bursts.length - 1; i >= 0; i--) {
        const b = bursts[i]
        b.vy += 0.22
        b.vx *= 0.985
        b.x += b.vx + Math.sin(time * 3 + b.phase) * 0.3
        b.y += b.vy
        b.life -= b.decay
        if (b.life <= 0 || b.y > H + 20) {
          bursts.splice(i, 1)
          continue
        }
        ctx.globalAlpha = Math.max(0, b.life) * 0.9
        ctx.fillStyle = '#f0f9ff'
        ctx.beginPath()
        ctx.arc(b.x, b.y, b.r, 0, Math.PI * 2)
        ctx.fill()
      }
      ctx.globalAlpha = 1

      // ---- organic snowdrifts on card crests ----
      for (const tg of targetsRef.current) {
        const cap = capsRef.current.get(tg.el)
        if (cap && cap.h > 0.15) drawDrift(tg, cap)
      }

      // regrow caps slowly after shed window
      for (const cap of capsRef.current.values()) {
        if (cap.shedUntil && t > cap.shedUntil && cap.h < MAX_DRIFT * 0.6) {
          cap.h = Math.min(MAX_DRIFT * 0.6, cap.h + 0.007)
        }
      }

      if (!ptrActive) {
        p.vx *= 0.9
        p.vy *= 0.9
      }
      p.active = false

      raf = requestAnimationFrame(tick)
    }

    const onSet = (e) => {
      const want = !!e.detail
      enabledRef.current = want
      try { localStorage.setItem(STORAGE_KEY, want ? '1' : '0') } catch {}
      emitState()
      if (want && mode !== 'on') {
        // natural start: every flake spawns above the viewport, caps start at 0
        mode = 'on'
        gust = 0
        sweepY = 0
        const count = Math.min(160, Math.floor((W * H) / 9000))
        flakesRef.current = Array.from({ length: count }, () => spawn())
        for (const c of capsRef.current.values()) {
          c.h = 0
          c.shedUntil = 0
        }
        if (!raf && running) raf = requestAnimationFrame(tick)
      } else if (!want && mode === 'on') {
        // cinematic clearing phase instead of abrupt clear
        mode = 'clearing'
        gust = 0
        sweepY = 0
        if (!raf && running) raf = requestAnimationFrame(tick)
      }
    }
    const onScroll = () => { lastScan = 0 }
    const onVis = () => {
      if (document.hidden) {
        running = false
        cancelAnimationFrame(raf)
      } else if (!running) {
        running = true
        raf = requestAnimationFrame(tick)
      }
    }

    resize()
    scanTargets()
    emitState()
    window.addEventListener('resize', resize)
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('vento:snow-set', onSet)
    window.addEventListener('pointermove', onPointerMove, { passive: true })
    window.addEventListener('pointerdown', onPointerDown, { passive: true })
    window.addEventListener('touchmove', onTouchMove, { passive: false })
    window.addEventListener('touchstart', onTouchStart, { passive: true })
    document.addEventListener('visibilitychange', onVis)
    raf = requestAnimationFrame(tick)

    return () => {
      running = false
      cancelAnimationFrame(raf)
      window.removeEventListener('resize', resize)
      window.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('vento:snow-set', onSet)
      window.removeEventListener('pointermove', onPointerMove)
      window.removeEventListener('pointerdown', onPointerDown)
      window.removeEventListener('touchmove', onTouchMove)
      window.removeEventListener('touchstart', onTouchStart)
      document.removeEventListener('visibilitychange', onVis)
    }
  }, [])

  return <canvas ref={canvasRef} className="snow-canvas" aria-hidden="true" />
}
