import client from './client'

// FR-33 设备配对（T06801）后端契约：web/routes/api_pairing.py
export type PairingCodeResult = {
  ok: boolean
  code: string
  expires_in: number
  expires_at: string
  pairing_urls: string[]
  qr_value: string
  note: string | null
}

export type PairedDevice = {
  id: number
  device_name: string
  platform: string
  issued_at: string | null
  last_seen_at: string | null
  active: boolean
}

export type ConsumeResult = {
  ok: boolean
  token: string
  device: PairedDevice & { user_id: string }
}

export const pairingApi = {
  createCode: () => client.post<PairingCodeResult>('/api/v3/pairing/code').then((r) => r.data),
  listDevices: () =>
    client.get<{ devices: PairedDevice[] }>('/api/v3/pairing/devices').then((r) => r.data.devices),
  revokeDevice: (id: number) =>
    client.delete<{ ok: boolean }>(`/api/v3/pairing/devices/${id}`).then((r) => r.data),
  // 移动端专用：无凭据调用（公开路径），base URL 由扫码/手输决定，不走全局 client 拦截器
  consume: (payload: { code: string; device_name: string; platform: string }, baseUrl?: string) =>
    (baseUrl ? fetch(`${baseUrl}/api/v3/pairing/consume`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }).then((r) => r.json()) : client.post<ConsumeResult>('/api/v3/pairing/consume', payload).then((r) => r.data)) as Promise<ConsumeResult>,
}
