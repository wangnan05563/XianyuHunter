/**
 * FR-28 副驾 API 客户端契约（T06875）
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const { getMock, postMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
}))

vi.mock('../client', () => ({ default: { get: getMock, post: postMock } }))

import { copilotApi } from '../copilot'

beforeEach(() => {
  getMock.mockReset()
  postMock.mockReset()
})

describe('copilotApi', () => {
  it('ask 走 POST /copilot/ask 并解包整段结果', async () => {
    postMock.mockResolvedValue({
      data: { answer: 'a', sources: [], degraded: true, tools_used: ['query_prices'], details: {}, latency_ms: 12 },
    })
    const res = await copilotApi.ask({ question: '最近哪些商品降价了' })
    expect(postMock).toHaveBeenCalledWith('/api/v3/copilot/ask', { question: '最近哪些商品降价了' })
    expect(res.degraded).toBe(true)
    expect(res.tools_used).toEqual(['query_prices'])
  })

  it('ask 可带 top_n 透传给后端', async () => {
    postMock.mockResolvedValue({ data: { answer: '', sources: [], degraded: false, tools_used: [], latency_ms: 0 } })
    await copilotApi.ask({ question: 'q', top_n: 8 })
    expect(postMock).toHaveBeenCalledWith('/api/v3/copilot/ask', { question: 'q', top_n: 8 })
  })

  it('getTools 走 GET /copilot/tools 并带 readonly 标记', async () => {
    getMock.mockResolvedValue({ data: { tools: [{ name: 'query_prices', domain: 'prices', description: 'd' }], readonly: true } })
    const res = await copilotApi.getTools()
    expect(getMock).toHaveBeenCalledWith('/api/v3/copilot/tools')
    expect(res.readonly).toBe(true)
  })
})
