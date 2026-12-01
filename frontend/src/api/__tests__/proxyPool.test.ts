/**
 * FR-18 代理池 API 客户端（T06867）
 *
 * 钉住与后端 api_proxy_pool.py 的契约：
 * 1. 端点路径与动词（GET /status /cooldowns /limits，POST /cooldown/reset /health /limits）；
 * 2. resetCooldown 不传 id 时必须显式发 proxy_id:null（后端语义=清空全部）；
 * 3. updateLimit 原样透传热更新字段。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const { getMock, postMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
}))

vi.mock('../client', () => ({ default: { get: getMock, post: postMock } }))

import { proxyPoolApi } from '../proxyPool'

beforeEach(() => {
  getMock.mockReset()
  postMock.mockReset()
})

describe('proxyPoolApi', () => {
  it('getStatus 走 GET /status 并解包 data', async () => {
    getMock.mockResolvedValue({ data: { ok: true, stats: { total: 3 }, probe: { available: true, reason: 'ok' } } })
    const res = await proxyPoolApi.getStatus()
    expect(getMock).toHaveBeenCalledWith('/api/v3/proxy-pool/status')
    expect(res.stats.total).toBe(3)
  })

  it('getCooldowns 走 GET /cooldowns', async () => {
    getMock.mockResolvedValue({ data: { ok: true, count: 1, items: [{ proxy_id: 2, remaining_sec: 9 }] } })
    const res = await proxyPoolApi.getCooldowns()
    expect(getMock).toHaveBeenCalledWith('/api/v3/proxy-pool/cooldowns')
    expect(res.items[0].proxy_id).toBe(2)
  })

  it('resetCooldown 指定 id 与清空全部（null）语义不同', async () => {
    postMock.mockResolvedValue({ data: { ok: true, cleared: 1 } })
    await proxyPoolApi.resetCooldown(7)
    expect(postMock).toHaveBeenCalledWith('/api/v3/proxy-pool/cooldown/reset', { proxy_id: 7 })
    await proxyPoolApi.resetCooldown()
    expect(postMock).toHaveBeenLastCalledWith('/api/v3/proxy-pool/cooldown/reset', { proxy_id: null })
  })

  it('triggerHealth 透传 scope/proxy_id', async () => {
    postMock.mockResolvedValue({ data: { ok: true, results: [{ proxy_id: 3, healthy: true }] } })
    await proxyPoolApi.triggerHealth({ scope: 'one', proxy_id: 3 })
    expect(postMock).toHaveBeenCalledWith('/api/v3/proxy-pool/health', { scope: 'one', proxy_id: 3 })
  })

  it('getLimits 返回规则与运行时桶', async () => {
    getMock.mockResolvedValue({
      data: { ok: true, rules: { 'a.com': { qps: 1, jitter_ratio: 0.3, max_queue: 64, description: '' } }, buckets: {} },
    })
    const res = await proxyPoolApi.getLimits()
    expect(getMock).toHaveBeenCalledWith('/api/v3/proxy-pool/limits')
    expect(res.rules['a.com'].qps).toBe(1)
  })

  it('updateLimit 走 POST /limits 并回带生效值', async () => {
    postMock.mockResolvedValue({ data: { ok: true, host: 'a.com', qps: 2.5 } })
    const res = await proxyPoolApi.updateLimit({ host: 'a.com', qps: 2.5, jitter_ratio: 0.2, max_queue: 32 })
    expect(postMock).toHaveBeenCalledWith('/api/v3/proxy-pool/limits', {
      host: 'a.com', qps: 2.5, jitter_ratio: 0.2, max_queue: 32,
    })
    expect(res.qps).toBe(2.5)
  })
})
