import axios from 'axios'

const API_BASE = import.meta.env.VITE_API_URL || '/api'
export { API_BASE }

export function getInitData() {
  if (typeof window === 'undefined') return ''
  const fromSdk = window.Telegram?.WebApp?.initData
  if (fromSdk) return fromSdk
  // Fallback: initData forwarded by parent for nested iframes (iOS simulator apps)
  try {
    const stored = localStorage.getItem('tg_init_data')
    if (stored) return stored
  } catch {}
  // Fallback: Telegram Desktop sometimes only exposes initData via URL hash
  try {
    const hash = window.location.hash || ''
    const m = hash.match(/tgWebAppData=([^&]+)/)
    if (m) return decodeURIComponent(m[1])
  } catch {}
  return import.meta.env.VITE_DEV_INIT_DATA || ''
}

const api = axios.create({
  baseURL: API_BASE,
  headers: { 'Content-Type': 'application/json' },
})

api.interceptors.request.use((config) => {
  const initData = getInitData()
  if (initData) {
    config.headers['X-Init-Data'] = initData
  }
  return config
})

export const usersApi = {
  getMe: () => api.get('/users/me'),
}

export const subscriptionApi = {
  get: () => api.get('/subscription/'),
  getHistory: () => api.get('/subscription/history'),
  createInvoice: () => api.post('/subscription/pay'),
  getPlans: () => api.get('/subscription/plans'),
  createInvoiceFor: (type, key) => api.post('/subscription/create-invoice', { type, key }),
}

export const commandsApi = {
  get: () => api.get('/commands/'),
  update: (command, value) => api.put('/commands/', { command, value }),
  reset: (command) => api.delete(`/commands/${command}`),
}

export const adminApi = {
  getUsers: (page = 1, limit = 20, search = '') =>
    api.get(`/admin/users?page=${page}&limit=${limit}${search ? `&search=${encodeURIComponent(search)}` : ''}`),
  getStats: () => api.get('/admin/stats'),
  getPending: () => api.get('/admin/pending'),
  getUserDetail: (id) => api.get(`/admin/user/${id}`),
  extendSub: (user_id, days) => api.post('/admin/extend_sub', { user_id, days }),
  toggleFree: (user_id, is_free) => api.post('/admin/toggle_free', { user_id, is_free }),
  banUser: (user_id, ban) => api.post('/admin/ban_user', { user_id, ban }),
}

export const statsApi = {
  get: () => api.get('/stats/'),
}

export const loginApi = {
  status:  ()  => api.get('/login/status'),
  request: ()  => api.post('/login/request'),
  check:   ()  => api.get('/login/check'),
  logout:  ()  => api.delete('/login/session'),
}

export const dashboardApi = {
  get: () => api.get('/dashboard'),
}

export const ventotvApi = {
  channels: () => api.get('/ventotv/channels'),
  ventoLive: () => api.get('/ventotv/vento-live'),
  epg: (channelId) => api.get(`/ventotv/epg/${channelId}`),
  remind: (data) => api.post('/ventotv/remind', data),
}

export const dropApi = {
  meta: (code) => api.get(`/drop/${code}`),
  unlock: (code, pin) => api.post(`/drop/${code}/unlock`, { pin }),
}

export const castApi = {
  create: (data) => api.post('/cast/create', data),
  state: (code) => api.get(`/cast/${code}`),
  rooms: () => api.get('/cast/rooms'),
  end: (code) => api.delete(`/cast/${code}`),
}

export const enhanceApi = {
  // Multipart upload — raw fetch to avoid axios JSON content-type conflicts.
  // Returns { blob, meta } where meta comes from response headers.
  run: async (file, mode, sendHd = false) => {
    const form = new FormData()
    form.append('file', file)
    form.append('mode', mode)
    if (sendHd) form.append('send_hd', '1')
    const initData = getInitData()
    const res = await fetch(`${API_BASE}/enhance`, {
      method: 'POST',
      headers: initData ? { 'X-Init-Data': initData } : {},
      body: form,
    })
    if (!res.ok) {
      let detail = 'Xatolik yuz berdi'
      try { detail = (await res.json())?.detail || detail } catch {}
      throw new Error(detail)
    }
    const blob = await res.blob()
    return {
      blob,
      meta: {
        mode: res.headers.get('X-Enhance-Mode') || mode,
        originalSize: parseInt(res.headers.get('X-Original-Size') || '0', 10),
        newSize: parseInt(res.headers.get('X-New-Size') || '0', 10),
        width: parseInt(res.headers.get('X-Width') || '0', 10),
        height: parseInt(res.headers.get('X-Height') || '0', 10),
      },
    }
  },
}

export const checkinApi = {
  claim: () => api.post('/checkin'),
  buyFreeze: () => api.post('/buy-freeze'),
}

export const giftsApi = {
  catalog: () => api.get('/gifts/catalog'),
  my: () => api.get('/gifts/my'),
  send: (receiver, gift_id, message) =>
    api.post('/gifts/send', { receiver, gift_id, message }),
  convert: (gift_id) => api.post('/gifts/convert', { gift_id }),
}

export const vencoinApi = {
  transfer: (receiver, amount) =>
    api.post('/vencoin/transfer', { receiver, amount }),
  settings: () => api.get('/vencoin/settings'),
}

export const profileApi = {
  saveBirthday: (birthday, first_name, last_name) =>
    api.post('/profile/birthday', { birthday, first_name, last_name }),
}

export const privacyApi = {
  toggle: (flag, value) => api.post('/privacy/toggle', { flag, value }),
}

export const settingsApi = {
  get: () => api.get('/settings'),
  update: (payload) => api.post('/settings', payload),
}

export const communityApi = {
  stats: () => api.get('/stats'),
}

export const botApi = {
  info: () => api.get('/bot-info'),
}

export const musicApi = {
  search: (q, limit = 8) => api.get('/music/search', { params: { q, limit } }),
  lyrics: (artist, title) => api.get('/music/lyrics', { params: { artist, title } }),
  sendToChat: (payload) => api.post('/music/send-to-chat', payload),
  // Multipart upload — raw fetch (max 8MB, in-memory on server)
  recognize: async (file) => {
    const form = new FormData()
    form.append('file', file)
    const initData = getInitData()
    const res = await fetch(`${API_BASE}/music/recognize`, {
      method: 'POST',
      headers: initData ? { 'X-Init-Data': initData } : {},
      body: form,
    })
    if (!res.ok) {
      let detail = 'Xatolik yuz berdi'
      try { detail = (await res.json())?.detail || detail } catch {}
      throw new Error(detail)
    }
    return res.json()
  },
}

export default api

export const promoApi = {
  redeem: (code) => api.post('/promo/redeem', { code }),
}

export const questsApi = {
  list: () => api.get('/quests'),
  claim: (quest_id) => api.post('/quests/claim', { quest_id }),
}
