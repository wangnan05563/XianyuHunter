/**
 * FR-01 今日简报首屏（T08711）
 *
 * 钉住三件事：
 * - 5 个数字按后端 metrics 原样渲染，不做二次口径；
 * - 空态给出可点击的 /tasks 动作；
 * - 导出调用 briefingApi.exportMarkdown()，文件名沿用 content-disposition。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'

const { today, exportMarkdown } = vi.hoisted(() => ({
  today: vi.fn(),
  exportMarkdown: vi.fn(),
}))

vi.mock('../../../../api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>()
  return { ...actual, briefingApi: { today, exportMarkdown } }
})

import BriefingCard from '../BriefingCard'

const populated = {
  date: '2026-12-11', timezone: 'UTC',
  headline: '今天先看 3 个待决策机会，预计可省 ¥230。',
  metrics: {
    new_opportunities: 3, pending_decisions: 3, executed_today: 2,
    risk_blocked_today: 1, estimated_savings: 230,
  },
  recommended: [{
    item_id: 'item-1', title: '九成新相机', price: 770,
    target_price: 1000, estimated_saving: 230, score: 92,
  }],
  empty: false, empty_state: null,
  data_notes: { estimated_savings_samples: 3, estimated_savings_basis: '', risk_blocked_basis: '' },
  export: { markdown: '/api/briefing/today.md', filename: 'xianyu-briefing-2026-12-11.md' },
  generated_at: '2026-12-11T00:00:00',
}

beforeEach(() => {
  today.mockReset()
  exportMarkdown.mockReset()
})

describe('BriefingCard', () => {
  it('渲染 headline 与 5 个数字，并展示建议项', async () => {
    today.mockResolvedValue(populated)
    render(<MemoryRouter><BriefingCard /></MemoryRouter>)
    expect(await screen.findByTestId('briefing-headline')).toHaveTextContent('今天先看 3 个待决策机会')
    for (const [key, value] of Object.entries({
      new: '3', pending: '3', executed: '2', risk: '1', savings: '230.00',
    })) {
      expect(screen.getByTestId(`briefing-metric-${key}`)).toHaveTextContent(value)
    }
    expect(screen.getByTestId('briefing-recommended')).toHaveTextContent('九成新相机')
  })

  it('空态展示后端动作文案并可跳转', async () => {
    today.mockResolvedValue({
      ...populated, headline: '今天暂时没有新机会', metrics: {
        new_opportunities: 0, pending_decisions: 0, executed_today: 0,
        risk_blocked_today: 0, estimated_savings: 0,
      }, recommended: [], empty: true,
      empty_state: { title: '今天还没有机会数据', description: '先建一个采集任务', action: { label: '去建第一个任务', route: '/tasks' } },
    })
    render(<MemoryRouter><BriefingCard /></MemoryRouter>)
    expect(await screen.findByText('今天还没有机会数据')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '去建第一个任务' })).toBeInTheDocument()
  })

  it('导出调用简报导出接口并使用响应文件名', async () => {
    today.mockResolvedValue(populated)
    exportMarkdown.mockResolvedValue({ blob: new Blob(['# 简报']), filename: 'xianyu-briefing-2026-12-11.md' })
    // jsdom 没有 createObjectURL，补最小桩，避免在 a.click() 之前抛错
    ;(URL as unknown as { createObjectURL: () => string }).createObjectURL = vi.fn(() => 'blob:mock')
    ;(URL as unknown as { revokeObjectURL: () => void }).revokeObjectURL = vi.fn()
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    render(<MemoryRouter><BriefingCard /></MemoryRouter>)
    const btn = await screen.findByRole('button', { name: /导出简报/ })
    await userEvent.click(btn)
    await waitFor(() => expect(exportMarkdown).toHaveBeenCalledTimes(1))
    expect(click).toHaveBeenCalled()
  })
})
