/**
 * FR-18 代理健康池与限速控制 API 客户端（T06867）
 * 后端：/api/v3/proxy-pool/{status,cooldowns,cooldown/reset,health,limits}
 */
import client from './client'

export interface ProxyPoolStats {
  total: number
  active: number
  disabled: number
  cooled: number
  available_for_acquire: number
  avg_latency_ms: number | null
  fail_threshold: number
  [key: string]: unknown
}

export interface ProxyPoolProbe {
  available: boolean
  reason: string
  detail?: string
}

export interface ProxyPoolStatus {
  ok: boolean
  stats: ProxyPoolStats
  probe: ProxyPoolProbe
}

export interface ProxyCooldownItem {
  proxy_id: number
  remaining_sec: number
}

export interface ProxyCooldowns {
  ok: boolean
  count: number
  items: ProxyCooldownItem[]
}

export interface ProxyHealthResult {
  proxy_id: number
  healthy?: boolean
  latency_ms?: number | null
  error?: string
  [key: string]: unknown
}

export interface ProxyHealthResponse {
  ok: boolean
  results: ProxyHealthResult[]
  count?: number
}

export interface DomainLimitRule {
  qps: number
  jitter_ratio: number
  max_queue: number
  description: string
}

export interface DomainLimitBucket {
  qps: number
  jitter_ratio: number
  max_queue: number
  next_in_sec?: number
  [key: string]: unknown
}

export interface DomainLimits {
  ok: boolean
  rules: Record<string, DomainLimitRule>
  buckets: Record<string, DomainLimitBucket>
}

export const proxyPoolApi = {
  async getStatus(): Promise<ProxyPoolStatus> {
    const resp = await client.get('/api/v3/proxy-pool/status')
    return resp.data
  },
  async getCooldowns(): Promise<ProxyCooldowns> {
    const resp = await client.get('/api/v3/proxy-pool/cooldowns')
    return resp.data
  },
  async resetCooldown(proxyId?: number | null): Promise<{ ok: boolean; cleared: number }> {
    const resp = await client.post('/api/v3/proxy-pool/cooldown/reset', {
      proxy_id: proxyId ?? null,
    })
    return resp.data
  },
  async triggerHealth(payload: {
    scope: 'all' | 'one'
    proxy_id?: number
  }): Promise<ProxyHealthResponse> {
    const resp = await client.post('/api/v3/proxy-pool/health', payload)
    return resp.data
  },
  async getLimits(): Promise<DomainLimits> {
    const resp = await client.get('/api/v3/proxy-pool/limits')
    return resp.data
  },
  async updateLimit(payload: {
    host: string
    qps: number
    jitter_ratio: number
    max_queue: number
    description?: string
  }): Promise<{ ok: boolean; host: string; qps: number }> {
    const resp = await client.post('/api/v3/proxy-pool/limits', payload)
    return resp.data
  },
}
