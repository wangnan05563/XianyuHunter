/**
 * FR-30 提案审批中心页面（T06880）
 *
 * 覆盖：三态渲染、详情 diff/impact/undo、确认令牌提交与列表即时刷新、
 * 410/409/403 中文错误、拒绝路径。
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { message } from 'antd'
import type { Proposal } from '@/api/proposals'

const { mockList, mockGet, mockConfirm, mockReject } = vi.hoisted(() => ({
  mockList: vi.fn(),
  mockGet: vi.fn(),
  mockConfirm: vi.fn(),
  mockReject: vi.fn(),
}))

vi.mock('@/api/proposals', () => ({
  proposalApi: {
    list: (...args: unknown[]) => mockList(...args),
    get: (...args: unknown[]) => mockGet(...args),
    confirm: (...args: unknown[]) => mockConfirm(...args),
    reject: (...args: unknown[]) => mockReject(...args),
    generate: vi.fn(),
  },
}))

import ProposalsPage, { proposalErrorMessage } from '../index'

function futureIso(minutes = 20): string {
  return new Date(Date.now() + minutes * 60 * 1000).toISOString()
}

function pastIso(minutes = 5): string {
  return new Date(Date.now() - minutes * 60 * 1000).toISOString()
}

function makeProposal(overrides: Partial<Proposal> = {}): Proposal {
  return {
    id: 'p1',
    kind: 'config_change',
    source: 'ai',
    title: '修改配置 2 项',
    status: 'pending',
    payload: { patch: { a: 1 } },
    diff: [
      { path: 'config.a', op: 'modify', old: 'old-value', new: 'new-value' },
      { path: 'config.secret_token', op: 'add', old: '', new: '' },
    ],
    impact: ['配置项将热更新：config.a', '写入前自动备份 config.yaml'],
    undo: {
      method: 'restore_original_values',
      originals: { 'config.a': 'old-value' },
      backup_hint: '可走配置备份恢复通道',
    },
    result: {},
    error_message: null,
    expires_at: futureIso(),
    created_at: pastIso(1),
    decided_at: null,
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  mockList.mockResolvedValue({ items: [], total: 0 })
  mockGet.mockResolvedValue(makeProposal())
  mockConfirm.mockResolvedValue({
    proposal_id: 'p1', status: 'executed', result: {}, error: null, audited: true,
  })
  mockReject.mockResolvedValue({ proposal_id: 'p1', status: 'rejected' })
})

afterEach(() => {
  // antd message 的自动关闭定时器会在 jsdom 环境销毁后触发 window 访问
  message.destroy()
})

describe('提案审批中心', () => {
  it('渲染 pending/expired/executed 三态并展示详情 diff、影响与撤销方式', async () => {
    mockList.mockResolvedValue({
      items: [
        makeProposal(),
        makeProposal({
          id: 'p2', title: '已过期提案', status: 'expired',
          expires_at: pastIso(), diff: [],
        }),
        makeProposal({
          id: 'p3', title: '已执行提案', status: 'executed',
          result: { written: true, backup_file: 'proposal-x.yaml.bak' },
        }),
      ],
      total: 3,
    })
    render(<ProposalsPage />)

    expect(await screen.findByText('修改配置 2 项')).toBeInTheDocument()
    expect(screen.getByTestId('proposal-status-pending')).toHaveTextContent('待确认')
    expect(screen.getByTestId('proposal-status-expired')).toHaveTextContent('已过期')
    expect(screen.getByTestId('proposal-status-executed')).toHaveTextContent('已执行')

    fireEvent.click(screen.getAllByRole('button', { name: '查看详情' })[0])
    expect(await screen.findByText('Diff')).toBeInTheDocument()
    expect(screen.getAllByText('config.a').length).toBeGreaterThan(0)
    expect(screen.getByText('new-value')).toBeInTheDocument()
    expect(screen.getByText('配置项将热更新：config.a')).toBeInTheDocument()
    expect(screen.getByText('restore_original_values')).toBeInTheDocument()
    expect(screen.getByText(/剩余 \d+ 秒/)).toBeInTheDocument()
    expect(mockGet).toHaveBeenCalledWith('p1')
  })

  it('一次性令牌确认成功后刷新列表与详情', async () => {
    const pending = makeProposal()
    const executed = makeProposal({
      status: 'executed', result: { written: true, backup_file: 'proposal-x.yaml.bak' },
    })
    mockList
      .mockResolvedValueOnce({ items: [pending], total: 1 })
      .mockResolvedValueOnce({ items: [executed], total: 1 })
    mockGet.mockResolvedValueOnce(pending).mockResolvedValueOnce(executed)

    render(<ProposalsPage />)
    await screen.findByText('修改配置 2 项')
    fireEvent.click(screen.getByRole('button', { name: '查看详情' }))
    const tokenInput = await screen.findByTestId('proposal-confirm-token')
    fireEvent.change(tokenInput, { target: { value: 'tok-once-123' } })
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }))

    await waitFor(() => expect(mockConfirm).toHaveBeenCalledWith('p1', 'tok-once-123'))
    expect(await screen.findByText('提案已执行并进入审计。')).toBeInTheDocument()
    await waitFor(() => expect(mockList).toHaveBeenCalledTimes(2))
    expect(mockGet).toHaveBeenCalledTimes(2)
    expect(await screen.findByTestId('proposal-status-executed')).toBeInTheDocument()
  })

  it('409/410/403 使用中文兜底提示', async () => {
    expect(proposalErrorMessage({ response: { status: 409 } }, 'fallback')).toContain('已被处理')
    expect(proposalErrorMessage({ response: { status: 410 } }, 'fallback')).toContain('已过期')
    expect(proposalErrorMessage({ response: { status: 403 } }, 'fallback')).toContain('令牌无效')
    expect(proposalErrorMessage(
      { response: { status: 409, data: { detail: '后端中文详情' } } }, 'fallback',
    )).toBe('后端中文详情')
  })

  it('确认遇到 410 时展示中文提示且不误报成功', async () => {
    mockList.mockResolvedValue({ items: [makeProposal()], total: 1 })
    mockConfirm.mockRejectedValue({ response: { status: 410, data: {} } })
    render(<ProposalsPage />)
    await screen.findByText('修改配置 2 项')
    fireEvent.click(screen.getByRole('button', { name: '查看详情' }))
    fireEvent.change(await screen.findByTestId('proposal-confirm-token'), {
      target: { value: 'stale-token' },
    })
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }))

    expect(await screen.findByText(/确认失败：提案已过期/)).toBeInTheDocument()
    expect(mockList).toHaveBeenCalledTimes(1)
  })

  it('拒绝提案走 reject 端点并刷新列表', async () => {
    mockList
      .mockResolvedValueOnce({ items: [makeProposal()], total: 1 })
      .mockResolvedValueOnce({ items: [makeProposal({ status: 'rejected' })], total: 1 })
    mockGet
      .mockResolvedValueOnce(makeProposal())
      .mockResolvedValueOnce(makeProposal({ status: 'rejected' }))

    render(<ProposalsPage />)
    await screen.findByText('修改配置 2 项')
    fireEvent.click(screen.getByRole('button', { name: '查看详情' }))
    fireEvent.click(await screen.findByRole('button', { name: '拒绝提案' }))
    await waitFor(() => expect(
      screen.getAllByRole('button', { name: '拒绝提案' }).length,
    ).toBeGreaterThan(1))
    fireEvent.click(screen.getAllByRole('button', { name: '拒绝提案' }).at(-1)!)

    await waitFor(() => expect(mockReject).toHaveBeenCalledWith('p1'))
    expect(await screen.findByText('提案已拒绝。')).toBeInTheDocument()
    expect(mockList).toHaveBeenCalledTimes(2)
  })

  it('本地已过期（剩余 0 秒）时禁用确认与拒绝', async () => {
    mockList.mockResolvedValue({ items: [makeProposal()], total: 1 })
    mockGet.mockResolvedValue(makeProposal({ expires_at: pastIso(1) }))
    render(<ProposalsPage />)
    await screen.findByText('修改配置 2 项')
    fireEvent.click(screen.getByRole('button', { name: '查看详情' }))

    expect((await screen.findAllByText('提案已过期，请重新生成后再确认。')).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '确认执行' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '拒绝提案' })).toBeDisabled()
    expect(screen.getByTestId('proposal-confirm-token')).toBeDisabled()
  })
})
