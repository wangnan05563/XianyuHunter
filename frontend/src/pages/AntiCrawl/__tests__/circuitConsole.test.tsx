/**
 * FR-17 熔断控制台 UI（T06794）
 * mock circuitApi，验证：五源渲染、总体状态徽章、解除按钮触发 Modal、
 * 未 confirm 时确认按钮 disabled、填写原因并勾选后 POST release 成功。
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import CircuitConsole from '../CircuitConsole'

const { circuitApiMock } = vi.hoisted(() => ({
  circuitApiMock: {
    getStatus: vi.fn(),
    release: vi.fn(),
    getHistory: vi.fn(),
  },
}))

vi.mock('../../../api/circuit', () => ({ circuitApi: circuitApiMock }))

const snapshotBase = {
  overall: 'open' as const,
  triggered_count: 2,
  affected_scopes: ['collect', 'evaluate'],
  ramp: { in_ramp: false, remaining_sec: 0, rate_factor: 1.0 },
  generated_at: '2026-12-01T04:00:00',
  sources: [
    {
      key: 'consecutive_failures' as const,
      label: '连续失败（WAF 熔断）',
      description: 'd',
      triggered: true,
      scopes: ['collect', 'evaluate'],
      affected_task_ids: [],
      affected_user_ids: [],
      detail: { failure_count: 3, threshold: 3, window_sec: 60 },
      requires_confirm: true,
    },
    {
      key: 'captcha_block' as const,
      label: '验证码拦截',
      description: 'd',
      triggered: false,
      scopes: ['collect'],
      affected_task_ids: [],
      affected_user_ids: [],
      detail: {},
      requires_confirm: true,
    },
    {
      key: 'abnormal_login' as const,
      label: '异常登录 / 账号风险',
      description: 'd',
      triggered: true,
      scopes: ['collect', 'evaluate', 'execute'],
      affected_task_ids: [],
      affected_user_ids: ['uA'],
      detail: {},
      requires_confirm: true,
    },
    {
      key: 'task_failure_threshold' as const,
      label: '单任务连续失败阈值',
      description: 'd',
      triggered: false,
      scopes: ['collect'],
      affected_task_ids: [],
      affected_user_ids: [],
      detail: {},
      requires_confirm: true,
    },
    {
      key: 'global_pause' as const,
      label: '全局运行暂停（人工触发）',
      description: 'd',
      triggered: false,
      scopes: [],
      affected_task_ids: [],
      affected_user_ids: [],
      detail: {},
      requires_confirm: true,
    },
  ],
}

beforeEach(() => {
  circuitApiMock.getStatus.mockResolvedValue({ status: 'ok', circuit: snapshotBase })
  circuitApiMock.getHistory.mockResolvedValue({ items: [], count: 0 })
  circuitApiMock.release.mockReset()
})

describe('CircuitConsole', () => {
  it('渲染五类熔断源与总体徽章', async () => {
    render(<CircuitConsole />)
    await waitFor(() => expect(screen.getByText('熔断控制台')).toBeInTheDocument())
    expect(screen.getByText('连续失败（WAF 熔断）')).toBeInTheDocument()
    expect(screen.getByText('验证码拦截')).toBeInTheDocument()
    expect(screen.getByText('异常登录 / 账号风险')).toBeInTheDocument()
    expect(screen.getByText('单任务连续失败阈值')).toBeInTheDocument()
    expect(screen.getByText('全局运行暂停（人工触发）')).toBeInTheDocument()
    expect(screen.getByText(/熔断中（2 项触发）/)).toBeInTheDocument()
    expect(screen.getByText('影响范围：collect / evaluate')).toBeInTheDocument()
  })

  it('仅触发态行展示解除按钮', async () => {
    render(<CircuitConsole />)
    await waitFor(() => expect(screen.getAllByText('触发')).toHaveLength(2))
    // 只匹配表格行内的"解 除"按钮，排除弹窗内"确认解除"
    const buttons = screen
      .getAllByRole('button')
      .filter((b) => /^解\s*除$/.test(b.textContent || ''))
    expect(buttons.length).toBe(2)
  })

  it('填写原因 + 勾选二次确认后调用 release 成功', async () => {
    circuitApiMock.release.mockResolvedValue({
      status: 'released',
      requires_confirmation: false,
      source: 'consecutive_failures',
      actions: ['waf.reset'],
      ramp: { in_ramp: true, remaining_sec: 120, rate_factor: 0.3 },
      audit_entries: 1,
    })
    render(<CircuitConsole />)
    const wafRow = await screen.findByText('连续失败（WAF 熔断）')
    const releaseBtn = wafRow
      .closest('tr')!
      .querySelector('button')!
    fireEvent.click(releaseBtn)
    const textarea = await screen.findByPlaceholderText(/请填写解除原因/)
    fireEvent.change(textarea, { target: { value: '已人工处理风控' } })
    const checkbox = screen.getByRole('checkbox')
    expect(checkbox).not.toBeChecked()
    fireEvent.click(checkbox)
    const okBtn = await screen.findByRole('button', { name: /确认解除/ })
    await waitFor(() => expect(okBtn).toBeEnabled())
    fireEvent.click(okBtn)
    await waitFor(() =>
      expect(circuitApiMock.release).toHaveBeenCalledWith({
        source: 'consecutive_failures',
        reason: '已人工处理风控',
        confirm: true,
      }),
    )
  })

  it('未填原因/未勾选时确认按钮 disabled', async () => {
    render(<CircuitConsole />)
    const wafRow = await screen.findByText('连续失败（WAF 熔断）')
    fireEvent.click(wafRow.closest('tr')!.querySelector('button')!)
    const okBtn = await screen.findByRole('button', { name: /确认解除/ })
    expect(okBtn).toBeDisabled()
  })
})
