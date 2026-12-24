/**
 * T06865 CircuitStatusBadge 单测
 * 覆盖：三态渲染、读取失败静默降级「未知」、15s 轮询、点击跳转反爬页
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api/circuit', () => ({
  circuitApi: { getStatus: vi.fn() },
}))

import { circuitApi } from '../../api/circuit'
import { CircuitStatusBadge } from '../CircuitStatusBadge'

const getStatus = circuitApi.getStatus as unknown as ReturnType<typeof vi.fn>

const snap = (overall: 'open' | 'ramp' | 'closed') => ({
  overall,
  triggered_count: overall === 'closed' ? 0 : 2,
  affected_scopes: overall === 'closed' ? [] : ['goofish_search'],
  sources: [],
  ramp: { in_ramp: overall === 'ramp', remaining_sec: 30, rate_factor: 0.5 },
  generated_at: '2026-12-02T00:00:00',
})

function renderBadge() {
  return render(
    <MemoryRouter initialEntries={['/tasks']}>
      <Routes>
        <Route path="/tasks" element={<CircuitStatusBadge />} />
        <Route path="/anticrawl" element={<div>console-probe-page</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

describe('CircuitStatusBadge', () => {
  beforeEach(() => {
    getStatus.mockReset()
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it.each([
    ['open', '熔断中'],
    ['ramp', '降速中'],
    ['closed', '正常'],
  ] as const)('渲染熔断快照 %s → 「%s」', async (overall, label) => {
    getStatus.mockResolvedValue({ status: 'ok', circuit: snap(overall) })
    renderBadge()
    expect(await screen.findByText(label)).toBeTruthy()
  })

  it('读取失败静默降级为「未知」，不抛错', async () => {
    getStatus.mockRejectedValue(new Error('network down'))
    renderBadge()
    expect(await screen.findByText('未知')).toBeTruthy()
  })

  it('首帧未返回前也显示「未知」而非空白', () => {
    getStatus.mockReturnValue(new Promise(() => {}))
    renderBadge()
    expect(screen.getByText('未知')).toBeTruthy()
  })

  it('每 15s 轮询一次状态', async () => {
    vi.useFakeTimers()
    getStatus.mockResolvedValue({ status: 'ok', circuit: snap('closed') })
    renderBadge()
    expect(getStatus).toHaveBeenCalledTimes(1)
    await vi.advanceTimersByTimeAsync(15100)
    expect(getStatus).toHaveBeenCalledTimes(2)
    await vi.advanceTimersByTimeAsync(15100)
    expect(getStatus).toHaveBeenCalledTimes(3)
  })

  it('点击徽标跳转反爬页熔断控制台', async () => {
    getStatus.mockResolvedValue({ status: 'ok', circuit: snap('open') })
    renderBadge()
    const badge = await screen.findByRole('button', { name: '熔断状态：熔断中' })
    fireEvent.click(badge)
    await waitFor(() => {
      expect(screen.getByText('console-probe-page')).toBeTruthy()
    })
  })
})
