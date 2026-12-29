import { useEffect, useRef } from 'react'
import * as THREE from 'three'

// GPU-friendly procedural 3D gift models — one shared component, geometry
// built per `type`. Rotates on Y, bobs, spins faster when `selected`.

const MAT = {
  gold: () => new THREE.MeshStandardMaterial({ color: 0xFACC15, metalness: 0.95, roughness: 0.22 }),
  goldDeep: () => new THREE.MeshStandardMaterial({ color: 0xD97706, metalness: 0.9, roughness: 0.3 }),
  ruby: () => new THREE.MeshPhysicalMaterial({ color: 0xDC2626, metalness: 0.3, roughness: 0.08, clearcoat: 1 }),
  emerald: () => new THREE.MeshPhysicalMaterial({ color: 0x059669, metalness: 0.2, roughness: 0.15, clearcoat: 0.8 }),
  diamond: () => new THREE.MeshPhysicalMaterial({ color: 0x67E8F9, metalness: 0.2, roughness: 0.05, clearcoat: 1.0, transparent: true, opacity: 0.92 }),
  cream: () => new THREE.MeshStandardMaterial({ color: 0xFFF7ED, roughness: 0.6 }),
  frosting: () => new THREE.MeshStandardMaterial({ color: 0xFBCFE8, roughness: 0.45 }),
  sponge: () => new THREE.MeshStandardMaterial({ color: 0xF9A8D4, roughness: 0.7 }),
  crimson: () => new THREE.MeshStandardMaterial({ color: 0xe11d48, roughness: 0.5 }),
  crimsonDark: () => new THREE.MeshStandardMaterial({ color: 0x9f1239, roughness: 0.55 }),
  leaf: () => new THREE.MeshStandardMaterial({ color: 0x059669, roughness: 0.6, side: THREE.DoubleSide }),
  stem: () => new THREE.MeshStandardMaterial({ color: 0x166534, roughness: 0.7 }),
  flame: () => new THREE.MeshBasicMaterial({ color: 0xFDE047 }),
  candle: () => new THREE.MeshStandardMaterial({ color: 0xE0F2FE, roughness: 0.4 }),
  ribbon: () => new THREE.MeshStandardMaterial({ color: 0xFACC15, metalness: 0.85, roughness: 0.25 }),
}

function buildDiamond() {
  const g = new THREE.Group()
  const crystal = new THREE.MeshPhysicalMaterial({
    color: 0x38bdf8,
    emissive: 0x0284c7,
    emissiveIntensity: 0.45,
    metalness: 0.35,
    roughness: 0.08,
    flatShading: true,
    transparent: true,
    opacity: 0.96,
  })

  // Brilliant-cut profile: table edge -> crown -> girdle -> pavilion -> culet
  const profile = [
    new THREE.Vector2(0.42, 0.60),   // table edge
    new THREE.Vector2(0.78, 0.30),   // crown facet mid
    new THREE.Vector2(0.88, 0.10),   // crown lower
    new THREE.Vector2(0.88, -0.04),  // girdle
    new THREE.Vector2(0.55, -0.35),  // pavilion upper
    new THREE.Vector2(0.0, -1.0),    // culet point
  ]
  const gemGeo = new THREE.LatheGeometry(profile, 16)
  const gem = new THREE.Mesh(gemGeo, crystal)
  g.add(gem)

  // flat octagonal table on top
  const tableGeo = new THREE.CylinderGeometry(0.42, 0.42, 0.07, 8)
  const table = new THREE.Mesh(tableGeo, crystal)
  table.position.y = 0.585
  g.add(table)

  // sharp facet edge highlights
  const edges = new THREE.LineSegments(
    new THREE.EdgesGeometry(gemGeo, 12),
    new THREE.LineBasicMaterial({ color: 0xE0F2FE, transparent: true, opacity: 0.7 })
  )
  g.add(edges)

  // inner white-cyan core glow
  const core = new THREE.Mesh(
    new THREE.OctahedronGeometry(0.42, 0),
    new THREE.MeshBasicMaterial({ color: 0xE0F2FE, transparent: true, opacity: 0.3 })
  )
  core.scale.set(1, 1.5, 1)
  g.add(core)

  // 5 orbiting star-glint sparkles
  const sparkles = []
  for (let i = 0; i < 5; i++) {
    const s = new THREE.Mesh(
      new THREE.OctahedronGeometry(0.045, 0),
      new THREE.MeshBasicMaterial({ color: 0xFFFFFF })
    )
    g.add(s)
    sparkles.push({ mesh: s, r: 1.15 + (i % 3) * 0.18, speed: 0.9 + i * 0.35, phase: i * 1.3, yOff: (i - 2) * 0.28 })
  }
  g.userData.sparkles = sparkles
  return g
}

function buildCrown() {
  const g = new THREE.Group()
  const gold = MAT.gold()
  // band
  const band = new THREE.Mesh(new THREE.CylinderGeometry(0.85, 0.95, 0.5, 24), gold)
  band.position.y = -0.25
  g.add(band)
  // 5 spikes
  for (let i = 0; i < 5; i++) {
    const a = (i / 5) * Math.PI * 2
    const spike = new THREE.Mesh(new THREE.ConeGeometry(0.14, 0.75, 8), gold)
    spike.position.set(Math.cos(a) * 0.72, 0.55, Math.sin(a) * 0.72)
    g.add(spike)
    const tip = new THREE.Mesh(new THREE.SphereGeometry(0.11, 10, 10), MAT.ruby())
    tip.position.set(Math.cos(a) * 0.72, 0.98, Math.sin(a) * 0.72)
    g.add(tip)
  }
  // gems on band front
  const gems = [MAT.ruby(), MAT.emerald(), MAT.emerald(), MAT.ruby()]
  gems.forEach((m, i) => {
    const a = -Math.PI / 2 + (i - 1.5) * 0.5
    const gem = new THREE.Mesh(new THREE.OctahedronGeometry(0.14, 0), m)
    gem.position.set(Math.cos(a) * 0.88, -0.2, Math.sin(a) * 0.88)
    g.add(gem)
  })
  return g
}

function buildCake() {
  const g = new THREE.Group()
  const flames = []
  // tiers
  const tiers = [
    { r: 0.95, h: 0.45, y: -0.55 },
    { r: 0.7, h: 0.4, y: 0.05 },
    { r: 0.45, h: 0.35, y: 0.55 },
  ]
  tiers.forEach((t, i) => {
    const sponge = new THREE.Mesh(new THREE.CylinderGeometry(t.r, t.r, t.h, 24), i % 2 ? MAT.sponge() : MAT.cream())
    sponge.position.y = t.y
    g.add(sponge)
    const frost = new THREE.Mesh(new THREE.TorusGeometry(t.r * 0.96, 0.07, 8, 32), MAT.frosting())
    frost.rotation.x = Math.PI / 2
    frost.position.y = t.y + t.h / 2
    g.add(frost)
  })
  // plate
  const plate = new THREE.Mesh(new THREE.CylinderGeometry(1.15, 1.25, 0.08, 28),
    new THREE.MeshStandardMaterial({ color: 0xE2E8F0, metalness: 0.6, roughness: 0.25 }))
  plate.position.y = -0.82
  g.add(plate)
  // candles + flames
  for (let i = 0; i < 3; i++) {
    const x = (i - 1) * 0.28
    const candle = new THREE.Mesh(new THREE.CylinderGeometry(0.035, 0.035, 0.5, 8), MAT.candle())
    candle.position.set(x, 1.05, 0)
    g.add(candle)
    const flame = new THREE.Mesh(new THREE.ConeGeometry(0.05, 0.16, 8), MAT.flame())
    flame.position.set(x, 1.4, 0)
    g.add(flame)
    flames.push(flame)
  }
  g.userData.flames = flames
  return g
}

function buildRose() {
  const g = new THREE.Group()
  // stem — curved tube
  const curve = new THREE.CatmullRomCurve3([
    new THREE.Vector3(0, -1.0, 0),
    new THREE.Vector3(0.15, -0.4, 0.1),
    new THREE.Vector3(-0.05, 0.2, -0.05),
    new THREE.Vector3(0, 0.75, 0),
  ])
  const stem = new THREE.Mesh(new THREE.TubeGeometry(curve, 16, 0.05, 6), MAT.stem())
  g.add(stem)
  // leaves
  for (const [x, y, z, ry] of [[0.3, -0.5, 0.1, 0.6], [-0.32, -0.2, -0.05, -0.7], [0.28, 0.1, 0.08, 0.9]]) {
    const leaf = new THREE.Mesh(new THREE.SphereGeometry(0.22, 10, 8), MAT.leaf())
    leaf.scale.set(1.4, 0.25, 0.7)
    leaf.position.set(x, y, z)
    leaf.rotation.y = ry
    leaf.rotation.z = 0.4
    g.add(leaf)
  }
  // rose head — layered petals (spiral of flattened spheres)
  const head = new THREE.Group()
  head.position.set(0, 0.85, 0)
  const layers = [
    { n: 7, r: 0.36, s: 0.17, tilt: 0.95 },
    { n: 6, r: 0.28, s: 0.15, tilt: 0.55 },
    { n: 5, r: 0.19, s: 0.13, tilt: 0.25 },
    { n: 4, r: 0.11, s: 0.11, tilt: 0.1 },
    { n: 3, r: 0.05, s: 0.09, tilt: 0 },
  ]
  let seed = 0
  layers.forEach((L, li) => {
    for (let i = 0; i < L.n; i++) {
      const a = (i / L.n) * Math.PI * 2 + li * 0.7
      const petal = new THREE.Mesh(
        new THREE.SphereGeometry(L.s, 10, 8),
        li % 2 ? MAT.crimson() : MAT.crimsonDark()
      )
      petal.scale.set(1.5, 0.55, 0.9)
      petal.position.set(Math.cos(a) * L.r, Math.sin(a * 2 + seed) * 0.06 + li * 0.02, Math.sin(a) * L.r)
      petal.rotation.set(L.tilt * Math.cos(a + seed), a, L.tilt * Math.sin(a + seed))
      petal.rotation.order = 'YXZ'
      head.add(petal)
      seed += 0.35
    }
  })
  head.scale.setScalar(1.3)
  g.add(head)
  return g
}

function buildBox() {
  const g = new THREE.Group()
  const boxMat = new THREE.MeshStandardMaterial({ color: 0xA855F7, metalness: 0.4, roughness: 0.35 })
  const box = new THREE.Mesh(new THREE.BoxGeometry(1.1, 0.85, 1.1), boxMat)
  box.position.y = -0.35
  g.add(box)
  const lid = new THREE.Mesh(new THREE.BoxGeometry(1.22, 0.14, 1.22), MAT.goldDeep())
  lid.position.y = 0.12
  g.add(lid)
  // ribbon cross
  const rb1 = new THREE.Mesh(new THREE.BoxGeometry(1.24, 0.88, 0.16), MAT.ribbon())
  rb1.position.y = -0.35
  const rb2 = new THREE.Mesh(new THREE.BoxGeometry(0.16, 0.88, 1.24), MAT.ribbon())
  rb2.position.y = -0.35
  g.add(rb1, rb2)
  // bow
  const bowL = new THREE.Mesh(new THREE.TorusGeometry(0.16, 0.06, 8, 14), MAT.ribbon())
  bowL.position.set(-0.14, 0.32, 0)
  bowL.rotation.y = Math.PI / 2
  const bowR = bowL.clone()
  bowR.position.x = 0.14
  const knot = new THREE.Mesh(new THREE.SphereGeometry(0.09, 10, 10), MAT.ribbon())
  knot.position.set(0, 0.32, 0)
  const tailL = new THREE.Mesh(new THREE.ConeGeometry(0.07, 0.3, 6), MAT.ribbon())
  tailL.position.set(-0.12, 0.05, 0.1)
  tailL.rotation.z = 0.4
  const tailR = tailL.clone()
  tailR.position.x = 0.12
  tailR.rotation.z = -0.4
  g.add(bowL, bowR, knot, tailL, tailR)
  return g
}

const BUILDERS = { diamond: buildDiamond, crown: buildCrown, cake: buildCake, rose: buildRose, box: buildBox }
const LIGHT_COLORS = { diamond: 0x22D3EE, crown: 0xFDE047, cake: 0xF9A8D4, rose: 0xFB7185, box: 0xC084FC }

export default function Gift3DCanvas({ type = 'box', selected = false, size = 96, className = '' }) {
  const mountRef = useRef(null)
  const selectedRef = useRef(selected)
  selectedRef.current = selected

  useEffect(() => {
    const mount = mountRef.current
    if (!mount) return

    const scene = new THREE.Scene()
    const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 50)
    camera.position.set(0, 0.15, 4.4)
    camera.lookAt(0, 0.05, 0)

    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true })
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.5))
    renderer.outputColorSpace = THREE.SRGBColorSpace
    mount.appendChild(renderer.domElement)

    const key = BUILDERS[type] ? type : 'box'
    const model = BUILDERS[key]()
    const tilt = new THREE.Group()
    tilt.add(model)
    tilt.rotation.x = -0.18
    scene.add(tilt)

    // lighting: ambient + key directional + colored rim point
    scene.add(new THREE.AmbientLight(0x8EA2FF, 0.55))
    const dir = new THREE.DirectionalLight(0xFFFFFF, 1.4)
    dir.position.set(3, 5, 4)
    scene.add(dir)
    const rim = new THREE.PointLight(LIGHT_COLORS[key] || 0xC084FC, 12, 12)
    rim.position.set(-3, 2.5, -2.5)
    scene.add(rim)

    let raf = 0
    let last = performance.now()
    let angle = Math.random() * Math.PI * 2

    const resize = () => {
      const w = mount.clientWidth || size
      const h = mount.clientHeight || size
      renderer.setSize(w, h, false)
      camera.aspect = w / h
      camera.updateProjectionMatrix()
    }
    resize()
    const ro = new ResizeObserver(resize)
    ro.observe(mount)

    const tick = (now) => {
      const dt = Math.min((now - last) / 1000, 0.05)
      last = now
      const speed = selectedRef.current ? 2.6 : 0.7
      angle += dt * speed
      model.rotation.y = angle
      tilt.position.y = Math.sin(now * 0.0016) * 0.09
      tilt.rotation.z = Math.sin(now * 0.0011) * 0.04
      // candle flame flicker
      const flames = model.userData?.flames
      if (flames) {
        const f = 1 + Math.sin(now * 0.03) * 0.18 + Math.sin(now * 0.047) * 0.1
        flames.forEach(fl => { fl.scale.set(1, f, 1) })
      }
      // diamond star-glint sparkles orbit
      const sparkles = model.userData?.sparkles
      if (sparkles) {
        sparkles.forEach(sp => {
          const a = now * 0.001 * sp.speed + sp.phase
          sp.mesh.position.set(Math.cos(a) * sp.r, sp.yOff + Math.sin(now * 0.002 + sp.phase) * 0.12, Math.sin(a) * sp.r)
          const tw = 0.6 + 0.4 * Math.sin(now * 0.006 + sp.phase * 2)
          sp.mesh.scale.setScalar(tw)
        })
      }
      renderer.render(scene, camera)
      raf = requestAnimationFrame(tick)
    }
    raf = requestAnimationFrame(tick)

    return () => {
      cancelAnimationFrame(raf)
      ro.disconnect()
      scene.traverse(o => {
        if (o.geometry) o.geometry.dispose()
        if (o.material) {
          (Array.isArray(o.material) ? o.material : [o.material]).forEach(m => m.dispose())
        }
      })
      renderer.dispose()
      if (renderer.domElement.parentNode === mount) mount.removeChild(renderer.domElement)
    }
  }, [type, size])

  return (
    <div
      ref={mountRef}
      className={`gift3d-canvas ${className}`}
      style={{ width: size, height: size }}
      aria-hidden="true"
    />
  )
}
