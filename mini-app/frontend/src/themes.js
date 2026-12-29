// Ko'rinish mavzulari — localStorage('vento_theme') + <html data-theme>

export const THEMES = {
  winter: {
    id: 'winter',
    name: "Qutb yog'dusi",
    desc: 'Qishki aurora, muz va qor',
    preview: 'linear-gradient(135deg,#02060f 0%,#0e7490 55%,#34d399 100%)',
    aurora: ['52,211,153', '34,211,238', '167,139,250'],
    sky: ['#02060f', '#040814', '#071022'],
    scene: 'fjord',
  },
  vento: {
    id: 'vento',
    name: 'Vento style',
    desc: "Kiber-binafsha, kumush va obsidian",
    preview: 'linear-gradient(135deg,#06040D 0%,#9333EA 55%,#C084FC 100%)',
    aurora: ['147,51,234', '192,132,252', '99,102,241'],
    sky: ['#06040D', '#0d0718', '#110822'],
    scene: 'none',
  },
  ios: {
    id: 'ios',
    name: 'iOS 27',
    desc: "Yorqin binafsha-ko'k glass",
    preview: 'linear-gradient(135deg,#1e1b4b 0%,#7c3aed 55%,#38bdf8 100%)',
    aurora: ['167,139,250', '96,165,250', '34,211,238'],
    sky: ['#0d0a24', '#141033', '#1b1445'],
    scene: 'none',
  },
  neon: {
    id: 'neon',
    name: 'Neon dark',
    desc: 'Chuqur zulmat va indigo',
    preview: 'linear-gradient(135deg,#050510 0%,#312e81 55%,#22d3ee 100%)',
    aurora: ['99,102,241', '34,211,238', '217,70,239'],
    sky: ['#050510', '#0a0a1e', '#101030'],
    scene: 'none',
  },
}

export const THEME_ORDER = ['winter', 'vento', 'ios', 'neon']

export function getTheme() {
  try {
    const t = localStorage.getItem('vento_theme')
    return THEMES[t] ? t : 'winter'
  } catch {
    return 'winter'
  }
}

export function applyTheme(id) {
  const theme = THEMES[id] ? id : 'winter'
  try { localStorage.setItem('vento_theme', theme) } catch {}
  document.documentElement.dataset.theme = theme
  window.dispatchEvent(new CustomEvent('vento:theme', { detail: theme }))
  return theme
}

export function initTheme() {
  applyTheme(getTheme())
}
