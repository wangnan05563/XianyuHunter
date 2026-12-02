/**
 * FR-30 提案审批 API 客户端契约（T06880）
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const { getMock, postMock } = vi.hoisted(() => ({
  getMock: vi.fn(),
  postMock: vi.fn(),
}))

vi.mock('../client', () => ({ default: { get: getMock, post: postMock } }))

import { proposalApi } from '../proposals'

beforeEach(() => {
  getMock.mockReset()
  postMock.mockReset()
})

describe('proposalApi', () => {
  it('列表按状态过滤并带 limit', async () => {
    getMock.mockResolvedValue({ data: { items: [], total: 0 } })
    await proposalApi.list('pending', 20)
    expect(getMock).toHaveBeenCalledWith('/api/v3/proposals', {
      params: { status: 'pending', limit: 20 },
    })
  })

  it('详情按 id 编码请求', async () => {
    getMock.mockResolvedValue({ data: { id: 'p 1' } })
    await proposalApi.get('p 1')
    expect(getMock).toHaveBeenCalledWith('/api/v3/proposals/p%201')
  })

  it('确认提交一次性令牌', async () => {
    postMock.mockResolvedValue({
      data: { proposal_id: 'p1', status: 'executed', result: {}, error: null, audited: true },
    })
    await proposalApi.confirm('p1', 'tok-1')
    expect(postMock).toHaveBeenCalledWith('/api/v3/proposals/p1/confirm', { token: 'tok-1' })
  })

  it('拒绝不带 body', async () => {
    postMock.mockResolvedValue({ data: { proposal_id: 'p1', status: 'rejected' } })
    await proposalApi.reject('p1')
    expect(postMock).toHaveBeenCalledWith('/api/v3/proposals/p1/reject')
  })

  it('生成端点返回一次性令牌（调用方不得持久化）', async () => {
    postMock.mockResolvedValue({
      data: {
        proposal_id: 'p1', kind: 'config_change', title: 't', status: 'pending',
        diff: [], impact: [], undo: {}, confirm_token: 'tok-once',
        expires_in_minutes: 30, note: '',
      },
    })
    const res = await proposalApi.generate({
      kind: 'config_change', payload: { patch: { a: 1 } }, source: 'ai',
    })
    expect(postMock).toHaveBeenCalledWith('/api/v3/proposals/generate', {
      kind: 'config_change', payload: { patch: { a: 1 } }, source: 'ai',
    })
    expect(res.confirm_token).toBe('tok-once')
  })
})
