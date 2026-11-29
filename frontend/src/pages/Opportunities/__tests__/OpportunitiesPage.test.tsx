import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App as AntdApp } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { opportunityApi } from '../../../api/opportunity'
import { taskApi } from '../../../api/task'
import OpportunitiesPage from '../OpportunitiesPage'

vi.mock('../../../api/opportunity', () => ({
  opportunityApi: {
    list: vi.fn(),
    updateStatus: vi.fn(),
    saveView: vi.fn(),
    deleteView: vi.fn(),
  },
}))

vi.mock('../../../api/task', () => ({
  taskApi: { options: vi.fn() },
}))

const QUEUE = {
  items: [
    {
      item_id: 'i1',
      title: 'MacBook Pro 14',
      price: 9000,
      region: '上海',
      want_cnt: 12,
      view_cnt: 300,
      first_seen: '2026-11-28T00:00:00',
      last_seen: '2026-11-29T00:00:00',
      age_days: 1,
      task_id: 't1',
      task_name: 'Mac 采集',
      target_price: 10000,
      estimated_saving: 1000,
      score: 90,
      risk_level: 'low',
      status: 'pending',
      status_label: '待决策',
      status_reason: '评分与价格均达标',
      sort_factors: { expected_saving: 1000, confidence: 0.9, freshness: 0.875, rank_score: 787.5 },
    },
  ],
  total: 1,
  limit: 100,
  offset: 0,
  counts: { pending: 1, observing: 0, needs_review: 0, executed: 0, missed: 0 },
  filters: { status: 'pending', task_id: null, q: null, sort: 'score', order: 'desc' },
  sort: { key: 'score', label: '综合排序', order: 'desc', formula: 'rank_score = 可省 × 可信度 × 新鲜度', explain: '可逐项核对' },
  views: [],
  generated_at: '2026-11-29T00:00:00',
}

function renderPage() {
  return render(
    <AntdApp>
      <MemoryRouter>
        <OpportunitiesPage />
      </MemoryRouter>
    </AntdApp>,
  )
}

describe('机会中心（T06774）', () => {
  beforeEach(() => {
    vi.mocked(opportunityApi.list).mockReset().mockResolvedValue(QUEUE as never)
    vi.mocked(opportunityApi.updateStatus).mockReset().mockResolvedValue({
      item_id: 'i1', status: 'observing', status_label: '观察',
    })
    vi.mocked(opportunityApi.saveView).mockReset()
    vi.mocked(opportunityApi.deleteView).mockReset()
    vi.mocked(taskApi.options).mockReset().mockResolvedValue({ items: [{ id: 't1', name: 'Mac 采集', keyword: 'mac' }], count: 1 })
  })

  it('默认只看待决策，并展示排序因子与可省金额', async () => {
    renderPage()
    expect(await screen.findByText('MacBook Pro 14')).toBeInTheDocument()
    expect(screen.getByText('待决策 1')).toBeInTheDocument()
    expect(screen.getByText('省 ¥1,000.00')).toBeInTheDocument()
    expect(screen.getByText('90 分')).toBeInTheDocument()
    await waitFor(() => expect(opportunityApi.list).toHaveBeenCalledWith(expect.objectContaining({ status: 'pending' })))
  })

  it('状态变更立即回写并刷新队列', async () => {
    renderPage()
    await screen.findByText('MacBook Pro 14')
    await userEvent.click(screen.getByRole('button', { name: '加入观察' }))
    await waitFor(() => expect(opportunityApi.updateStatus).toHaveBeenCalledWith('i1', 'observing'))
    await waitFor(() => expect(opportunityApi.list).toHaveBeenCalledTimes(2))
  })

  it('可切换表格视图并保留排序口径', async () => {
    renderPage()
    await screen.findByText('MacBook Pro 14')
    await userEvent.click(screen.getByText('表格'))
    expect(await screen.findByText('预计可省')).toBeInTheDocument()
    expect(screen.getByText(/rank_score = 可省/)).toBeInTheDocument()
  })

  it('当前筛选可保存为视图', async () => {
    vi.mocked(opportunityApi.saveView).mockResolvedValue({
      id: 'v1', name: '高可省', filters: { status: 'pending', sort: 'score', order: 'desc' }, updated_at: '2026-11-29T00:00:00',
    })
    renderPage()
    await screen.findByText('MacBook Pro 14')
    await userEvent.click(screen.getByRole('button', { name: '保存视图' }))
    await userEvent.type(screen.getByPlaceholderText('例如：只看待决策高可省'), '高可省')
    await userEvent.click(screen.getByRole('button', { name: /^保\s*存$/ }))
    await waitFor(() => expect(opportunityApi.saveView).toHaveBeenCalledWith('高可省', expect.objectContaining({ status: 'pending' })))
  })
})
