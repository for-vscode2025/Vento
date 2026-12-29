import { chromium } from 'playwright'

const BASE = 'http://127.0.0.1:5173/?arena=1&uid=8631736323'
const API = 'http://127.0.0.1:8080'
const UID = 8631736323

async function api(path, opts) {
  const r = await fetch(`${API}${path}`, opts)
  const text = await r.text()
  let json
  try { json = JSON.parse(text) } catch { json = { raw: text } }
  if (!r.ok) throw new Error(`${path} ${r.status}: ${text}`)
  return json
}

async function clearWalls(state) {
  for (const w of state.walls || []) {
    await api('/api/empire/wall', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_id: UID, action: 'remove', wall_id: w.id })
    })
  }
}

async function main() {
  const errors = []
  const pageErrors = []
  const consoleErrors = []

  let state = await api(`/api/empire/state?user_id=${UID}`)
  await clearWalls(state)

  const buy = await api('/api/empire/wall', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ user_id: UID, action: 'buy', gx: 3, gy: 2, rot: 0 })
  })
  const wallId = buy.wall.id
  console.log('placed wall', wallId, 'rot=0')

  const browser = await chromium.launch({ headless: true, channel: 'chrome' })
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } })
  page.on('pageerror', (e) => pageErrors.push(String(e)))
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(msg.text())
  })

  await page.goto(BASE, { waitUntil: 'domcontentloaded', timeout: 60000 })
  await page.waitForFunction(() => Array.isArray(window.__arenaWallMeshes) && window.__arenaWallMeshes.length > 0, null, { timeout: 20000 })
  await page.waitForTimeout(600)

  let meshes = await page.evaluate(() => window.__arenaWallMeshes)
  console.log('meshes before rotate', meshes)
  const before = meshes.find((m) => m.id === wallId)
  if (!before) errors.push('wall mesh missing after load')
  else if (Math.abs(before.rotationY) > 0.01) errors.push(`expected rotationY~0 got ${before.rotationY}`)

  // ASKARLAR modal
  await page.getByRole('button', { name: 'ASKARLAR' }).click()
  await page.waitForTimeout(400)
  await page.getByRole('button', { name: 'X' }).click()
  await page.waitForTimeout(300)
  console.log('ASKARLAR [X] close OK')

  // Select placed wall and rotate via AYLANTIRISH
  const selected = await page.evaluate((id) => window.__arenaSelectWall?.(id), wallId)
  if (!selected) errors.push('__arenaSelectWall failed')
  await page.waitForTimeout(400)

  await page.getByRole('button', { name: 'AYLANTIRISH' }).click()
  await page.waitForFunction(
    (id) => window.__arenaWallMeshes?.some((m) => m.id === id && m.rot === 1),
    wallId,
    { timeout: 10000 }
  )
  meshes = await page.evaluate(() => window.__arenaWallMeshes)
  const after1 = meshes.find((m) => m.id === wallId)
  console.log('after AYLANTIRISH', after1)
  if (!after1 || after1.rot !== 1) errors.push('rot not 1 after AYLANTIRISH')
  if (!after1 || Math.abs(after1.rotationY - Math.PI / 2) > 0.05) {
    errors.push(`rotationY not PI/2 got ${after1?.rotationY}`)
  } else {
    console.log('3D wall rotation.y = PI/2 OK')
  }

  // Toggle back
  await page.getByRole('button', { name: 'AYLANTIRISH' }).click()
  await page.waitForFunction(
    (id) => window.__arenaWallMeshes?.some((m) => m.id === id && m.rot === 0),
    wallId,
    { timeout: 10000 }
  )
  meshes = await page.evaluate(() => window.__arenaWallMeshes)
  const after2 = meshes.find((m) => m.id === wallId)
  console.log('after second AYLANTIRISH', after2)
  if (!after2 || Math.abs(after2.rotationY) > 0.05) {
    errors.push(`rotationY not 0 after toggle-back got ${after2?.rotationY}`)
  }

  // UPGRADE
  await page.getByRole('button', { name: 'UPGRADE' }).click()
  await page.waitForTimeout(900)
  console.log('UPGRADE OK')

  // Re-select and KO'CHIRISH then place
  await page.evaluate((id) => window.__arenaSelectWall?.(id), wallId)
  await page.waitForTimeout(300)
  await page.getByRole('button', { name: "KO'CHIRISH" }).click()
  await page.waitForTimeout(400)
  const canvas = page.locator('canvas').first()
  const box = await canvas.boundingBox()
  await page.mouse.click(box.x + box.width * 0.7, box.y + box.height * 0.35)
  await page.waitForTimeout(1000)
  console.log("KO'CHIRISH place attempted")

  // Re-select and OLIB TASHLASH
  state = await api(`/api/empire/state?user_id=${UID}`)
  const still = state.walls.find((w) => w.id === wallId) || state.walls[0]
  if (still) {
    await page.evaluate((id) => window.__arenaSelectWall?.(id), still.id)
    await page.waitForTimeout(300)
    if (await page.getByRole('button', { name: 'OLIB TASHLASH' }).count()) {
      await page.getByRole('button', { name: 'OLIB TASHLASH' }).click()
      await page.waitForTimeout(900)
      console.log('OLIB TASHLASH OK')
    }
  }

  // Battle flow
  await page.goto(BASE, { waitUntil: 'domcontentloaded' })
  await page.waitForTimeout(1200)
  await page.getByRole('button', { name: 'JANG QIDIRISH' }).click()
  await page.waitForTimeout(1500)
  if (!(await page.getByText('DUSHMAN BAZASI').count())) errors.push('scout missing')
  else {
    await page.getByRole('button', { name: 'HUJUM QILISH' }).click()
    await page.waitForTimeout(700)
    if (!(await page.getByText('REJA TUZISH').count())) errors.push('REJA TUZISH missing')
    else {
      await page.getByRole('button', { name: /HUJUM BOSHlash/i }).click()
      await page.waitForTimeout(1000)
      if (!(await page.getByText('JANG!').count())) errors.push('JANG! missing')
      else console.log('JANG QIDIRISH -> REJA TUZISH -> JANG! OK')
    }
  }

  const filteredConsole = consoleErrors.filter((e) => !/favicon|Download the React DevTools/i.test(e))
  console.log('pageErrors', pageErrors)
  console.log('consoleErrors', filteredConsole)
  if (pageErrors.length) errors.push(...pageErrors.map((e) => `pageerror:${e}`))

  await browser.close()

  if (errors.length) {
    console.error('FAIL', errors)
    process.exit(1)
  }
  console.log('PASS')
}

main().catch((e) => {
  console.error(e)
  process.exit(1)
})
