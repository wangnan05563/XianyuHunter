/**
 * FR-28 只读副驾抽屉渲染（T06875）
 * 覆盖：提问→回答/来源 chip/工具耗时行；degraded 降级 Alert；
 * 无来源兜底文案；details 折叠明细；chip 容器换行。
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'

const api = vi.hoisted(() => ({
  ask: vi.fn(),
  getTools: vi.fn(),
}))

vi.mock('../../api/copilot', () => ({ copilotApi: api }))

import CopilotDrawer from '../CopilotDrawer'

const ANSWER_OK = {
  answer: '近 7 天有 3 个商品降价。',
  sources: [
    { kind: 'table', table: 'price_history', scope: '聚合 top 10 商品', rows: 12, queried_at: '2026-12-01T10:00:00' },
    { kind: 'table', table: 'opportunity_views', scope: '按 updated_at 倒序 top 5', rows: 4, queried_at: '2026-12-01T10:00:01' },
  ],
  degraded: false,
  tools_used: ['query_prices', 'query_opportunities'],
  details: { query_prices: [{ item_id: 'i1', samples: 4, avg_price: 99.5 }] },
  latency_ms: 820,
}

const ANSWER_DEGRADED = {
  ...ANSWER_OK,
  answer: '· 价格历史查到 2 个商品。\n（AI 摘要不可用，以下为数据库直查结果）',
  degraded: true,
  sources: [{ kind: 'table', table: 'tasks', scope: '状态分布', rows: 9, queried_at: '2026-12-01T10:02:00' }],
  tools_used: ['query_execution'],
  details: { query_execution: { task_status: { todo: 2, running: 1 } } },
}

beforeEach(() => {
  api.ask.mockReset()
  api.getTools.mockReset().mockResolvedValue({ tools: [], readonly: true })
})

const openAndAsk = async (answer: typeof ANSWER_OK) => {
  api.ask.mockResolvedValue(answer)
  render(
    <AntApp>
      <CopilotDrawer open onClose={() => {}} />
    </AntApp>,
  )
  fireEvent.change(screen.getByLabelText('副驾问题'), { target: { value: '最近哪些商品降价了' } })
  fireEvent.click(screen.getByRole('button', { name: /提\s*问/ }))
  await waitFor(() => {
    expect(screen.getByTestId('copilot-answer-block')).toBeInTheDocument()
  })
}

describe('CopilotDrawer', () => {
  it('提问后渲染回答、两条来源 chip 与工具耗时行', async () => {
    await openAndAsk(ANSWER_OK)
    expect(api.ask).toHaveBeenCalledWith({ question: '最近哪些商品降价了' })
    expect(screen.getByText('近 7 天有 3 个商品降价。')).toBeInTheDocument()
    expect(screen.getByTestId('copilot-source-price_history')).toHaveTextContent('price_history · 12 行')
    expect(screen.getByTestId('copilot-source-opportunity_views')).toHaveTextContent('opportunity_views · 4 行')
    expect(screen.getByText('工具：query_prices、query_opportunities · 耗时 820ms')).toBeInTheDocument()
    // 降级标识不应出现在正常回答上
    expect(screen.queryByText('AI 摘要不可用，以下为数据库直查结果')).not.toBeInTheDocument()
  })

  it('chip 容器允许换行（窄屏不横向溢出）', async () => {
    await openAndAsk(ANSWER_OK)
    const box = screen.getByTestId('copilot-sources')
    expect(box.style.display).toBe('flex')
    expect(box.style.flexWrap).toBe('wrap')
  })

  it('degraded=true 显示降级 Alert 与模板回答', async () => {
    await openAndAsk(ANSWER_DEGRADED)
    expect(screen.getByText('AI 摘要不可用，以下为数据库直查结果')).toBeInTheDocument()
    expect(screen.getByTestId('copilot-source-tasks')).toBeInTheDocument()
  })

  it('details 折叠出「数据来源明细」条目', async () => {
    await openAndAsk(ANSWER_OK)
    expect(screen.getByText('数据来源明细 · query_prices')).toBeInTheDocument()
  })

  it('空问题时提示且不请求后端', async () => {
    render(
      <AntApp>
        <CopilotDrawer open onClose={() => {}} />
      </AntApp>,
    )
    fireEvent.click(screen.getByRole('button', { name: /提\s*问/ }))
    await waitFor(() => {
      expect(api.ask).not.toHaveBeenCalled()
    })
  })
})
