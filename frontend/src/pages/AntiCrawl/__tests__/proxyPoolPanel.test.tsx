/**
 * FR-18 代理池面板渲染与交互（T06867）
 * 覆盖：统计渲染、单条/全部冷却重置（全部需二次确认）、
 * QPS 行内编辑→POST 后 GET 回读、批量健康检查触发。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'

const api = vi.hoisted(() => ({
  getStatus: vi.fn(),
  getCooldowns: vi.fn(),
  resetCooldown: vi.fn(),
  triggerHealth: vi.fn(),
  getLimits: vi.fn(),
  updateLimit: vi.fn(),
}))

vi.mock('../../../api/proxyPool', () => ({ proxyPoolApi: api }))

import ProxyPoolPanel from '../ProxyPoolPanel'

const STATUS = {
  ok: true,
  stats: {
    total: 10, active: 7, disabled: 1, cooled: 2,
    available_for_acquire: 5, avg_latency_ms: 312.4, fail_threshold: 3,
  },
  probe: { available: true, reason: 'ok' },
}

const COOLDOWNS = {
  ok: true,
  count: 2,
  items: [
    { proxy_id: 3, remaining_sec: 42.3 },
    { proxy_id: 8, remaining_sec: 9 },
  ],
}

const LIMITS = {
  ok: true,
  rules: {
    'search.goofish.com': { qps: 0.5, jitter_ratio: 0.3, max_queue: 64, description: '搜索域' },
  },
  buckets: {
    'search.goofish.com': { qps: 0.5, jitter_ratio: 0.3, max_queue: 64, next_in_sec: 1.25 },
  },
}

beforeEach(() => {
  api.getStatus.mockReset().mockResolvedValue(STATUS)
  api.getCooldowns.mockReset().mockResolvedValue(COOLDOWNS)
  api.getLimits.mockReset().mockResolvedValue(LIMITS)
  api.resetCooldown.mockReset().mockResolvedValue({ ok: true, cleared: 1 })
  api.triggerHealth.mockReset().mockResolvedValue({
    ok: true,
    results: [{ proxy_id: 1, healthy: true }, { proxy_id: 2, healthy: false }],
  })
  api.updateLimit.mockReset().mockResolvedValue({ ok: true, host: 'search.goofish.com', qps: 2 })
})

const renderPanel = () => render(
  <AntApp>
    <ProxyPoolPanel />
  </AntApp>,
)

describe('ProxyPoolPanel', () => {
  it('渲染池统计、探测结论与冷却倒计时', async () => {
    renderPanel()
    await waitFor(() => {
      expect(screen.getByTestId('proxy-pool-panel')).toBeInTheDocument()
    })
    expect(screen.getByText('可取代理')).toBeInTheDocument()
    expect(screen.getByTestId('pool-stat-代理总数')).toHaveTextContent('10')
    expect(screen.getByTestId('pool-stat-冷却中')).toHaveTextContent('2')
    expect(screen.getByTestId('pool-stat-平均延迟')).toHaveTextContent('312ms')
    expect(screen.getByText('42.3s')).toBeInTheDocument()
    expect(screen.getByText('下个令牌 1.25s')).toBeInTheDocument()
  })

  it('单条重置按 proxy_id 调用并回读冷却表', async () => {
    renderPanel()
    await waitFor(() => expect(screen.getByText('42.3s')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: '重置代理 3 冷却' }))
    await waitFor(() => {
      expect(api.resetCooldown).toHaveBeenCalledWith(3)
      expect(api.getCooldowns).toHaveBeenCalledTimes(2)
    })
  })

  it('全部重置必须先经二次确认再发 proxy_id:null', async () => {
    renderPanel()
    await waitFor(() => expect(screen.getByText('42.3s')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /全部重置/ }))
    await waitFor(() => {
      // antd App modal 会把标题渲染两处（modal-title + confirm-title），只断言存在
      expect(screen.getAllByText('清空全部代理冷却？').length).toBeGreaterThan(0)
    })
    expect(api.resetCooldown).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /确认清空/ }))
    await waitFor(() => {
      expect(api.resetCooldown).toHaveBeenCalledWith(null)
    })
  })

  it('修改 QPS 后保存：POST 新规则并以 GET /limits 回读', async () => {
    renderPanel()
    await waitFor(() => {
      expect(screen.getByLabelText('search.goofish.com QPS')).toBeInTheDocument()
    })
    fireEvent.change(screen.getByLabelText('search.goofish.com QPS'), { target: { value: '2' } })
    fireEvent.click(await screen.findByRole('button', { name: /保\s*存/ }))
    await waitFor(() => {
      expect(api.updateLimit).toHaveBeenCalledWith({
        host: 'search.goofish.com',
        qps: 2,
        jitter_ratio: 0.3,
        max_queue: 64,
        description: '搜索域',
      })
      expect(api.getLimits).toHaveBeenCalledTimes(2)
    })
    // 保存成功后该行恢复未修改态，保存按钮消失
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /保\s*存/ })).not.toBeInTheDocument()
    })
  })

  it('健康检查按钮触发全量检查并汇报可用数', async () => {
    renderPanel()
    await waitFor(() => expect(screen.getByTestId('pool-stat-代理总数')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /健康检查/ }))
    await waitFor(() => {
      expect(api.triggerHealth).toHaveBeenCalledWith({ scope: 'all' })
    })
  })
})
