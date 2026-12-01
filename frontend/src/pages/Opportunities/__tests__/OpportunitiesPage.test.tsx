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
    batch: vi.fn(),
    detail: vi.fn(),
    saveView: vi.fn(),
    deleteView: vi.fn(),
    explain: vi.fn(),
    counterfactual: vi.fn(),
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

const DETAIL = {
  ...QUEUE.items[0],
  description: '国行整机，电池循环 30 次。',
  seller_id: 's1',
  images: [],
  seller: { id: 's1', nick: '老卖家', credit_score: 720, register_days: 1800, in_blacklist: 0 },
  price_trend: {
    window_days: 30,
    sample_size: 2,
    as_of: '2026-11-29T00:00:00',
    points: [
      { at: '2026-11-27T00:00:00', price: 9500, source: 'collect' },
      { at: '2026-11-29T00:00:00', price: 9000, source: 'collect' },
    ],
    min_price: 9000,
    max_price: 9500,
    avg_price: 9250,
    latest_price: 9000,
    change_pct: -5.3,
    note: '近 30 天 2 个快照',
  },
  benchmark: {
    window_days: 30,
    sample_size: 4,
    as_of: '2026-11-29T00:00:00',
    median_price: 9200,
    low_price: 8800,
    high_price: 9600,
    p25_price: 9000,
    p75_price: 9400,
    delta_pct: -2.2,
    note: '同任务近 30 天 4 个样本',
  },
  seller_dimensions: [
    { key: 'professional', label: '专业度', score: 85, weight: 30, available: true, factors: ['在售 3 件', '30 天发布 2 条'] },
    { key: 'credit', label: '信用', score: 90, weight: 30, available: true, factors: ['信用分 720'] },
    { key: 'dispute', label: '纠纷', score: 80, weight: 25, available: true, factors: ['差评 0 条'] },
    { key: 'price', label: '价格', score: 95, weight: 15, available: true, factors: ['当前价 9000 元'] },
  ],
  risk: {
    level: 'low',
    label: '低风险',
    reasons: ['四维评分与价格均达到机会阈值'],
    suggested_action: '可进入批量决策；出手前核对卖家最近评价与发货地',
  },
  decision_trail: [
    { at: '2026-11-28T00:00:00', type: 'discovered', title: '进入采集池', detail: '任务首次发现' },
  ],
  similar: [
    { item_id: 'i2', title: 'MacBook Pro 13', price: 8800, score: 80, status: 'pending', status_label: '待决策', price_diff_pct: -2.2 },
  ],
  generated_at: '2026-11-29T00:00:00',
}

const BATCH_ITEM = {
  item_id: 'i1',
  title: 'MacBook Pro 14',
  status_before: 'pending',
  status_label_before: '待决策',
  decision: null,
  passed: true,
  warnings: [],
  checks: [
    { key: 'queue', label: '机会队列', status: 'pass', detail: '最新评估为低风险，仍在机会队列', blocking: true },
    { key: 'state', label: '决策状态', status: 'pass', detail: '当前状态「待决策」，可批准', blocking: true },
    { key: 'price', label: '价格检查', status: 'pass', detail: '当前价 9000.00 元，目标价 10000.00 元', blocking: true },
    { key: 'login', label: '登录态', status: 'pass', detail: '当前账号存有 1 条 Cookie', blocking: true },
    { key: 'duplicate', label: '重复检查', status: 'pass', detail: '无重复真实订单/批准记录', blocking: true },
    { key: 'quota', label: '单日额度', status: 'pass', detail: '未配置单日上限；今日已真实落单 0 次', blocking: true },
    { key: 'address', label: '收货地址', status: 'warn', detail: '任务地区「上海」已配置；收货地址仍需在支付页人工确认', blocking: false },
  ],
}

const BATCH_PREFLIGHT = {
  batch_id: 'b1b2b3b4c5d6',
  action: 'approve',
  action_label: '批准执行',
  status: 'confirmation_required',
  requires_confirmation: true,
  requested: 1,
  succeeded: 0,
  failed: 0,
  applied_count: 0,
  note: null,
  request_id: null,
  items: [BATCH_ITEM],
  audit: { table: 'opportunity_actions', batch_id: 'b1b2b3b4c5d6', entries: 0, status: 'confirmation_required' },
  message: '已完成 1 条服务端检查；批准属于危险动作，请确认检查清单后再次提交',
  generated_at: '2026-11-29T00:00:00',
}

const BATCH_APPLIED = {
  ...BATCH_PREFLIGHT,
  status: 'applied',
  requires_confirmation: false,
  succeeded: 1,
  applied_count: 1,
  message: '已批量批准执行 1 条机会',
  audit: { table: 'opportunity_actions', batch_id: 'b1b2b3b4c5d6', entries: 1, status: 'applied' },
  items: [{
    ...BATCH_ITEM,
    status_after: 'pending',
    status_label_after: '待决策',
    decision_after: { action: 'approved', label: '已批准待执行', note: null, at: '2026-11-29T00:00:00' },
  }],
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

describe('机会中心（T06774-T06775）', () => {
  beforeEach(() => {
    vi.mocked(opportunityApi.list).mockReset().mockResolvedValue(QUEUE as never)
    vi.mocked(opportunityApi.updateStatus).mockReset().mockResolvedValue({
      item_id: 'i1', status: 'observing', status_label: '观察',
    })
    vi.mocked(opportunityApi.batch).mockReset()
    vi.mocked(opportunityApi.saveView).mockReset()
    vi.mocked(opportunityApi.deleteView).mockReset()
    vi.mocked(opportunityApi.detail).mockReset().mockResolvedValue(DETAIL as never)
    vi.mocked(opportunityApi.explain).mockReset().mockResolvedValue({
      item_id: 'i1',
      explanation: {
        verdict: 'recommended', headline: '综合评分 82（low），达到推荐线', score: 82,
        risk_level: 'low', data_quality: null, factors: [], why: [], reject_reasons: [],
        price_context: null, traceable: true,
      },
      counterfactual_guide: { supported_fields: ['price', 'seller_on_sale_count'], usage: '', disclaimer: '免责声明' },
    } as never)
    vi.mocked(opportunityApi.counterfactual).mockReset()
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

  it('批量批准先做服务端检查，二次确认后才提交', async () => {
    vi.mocked(opportunityApi.batch)
      .mockResolvedValueOnce(BATCH_PREFLIGHT as never)
      .mockResolvedValueOnce(BATCH_APPLIED as never)
    renderPage()
    await screen.findByText('MacBook Pro 14')

    await userEvent.click(screen.getByLabelText('选择 MacBook Pro 14'))
    expect(screen.getByText(/已选/)).toHaveTextContent('1')
    await userEvent.click(screen.getByRole('button', { name: '批量批准' }))

    await waitFor(() => expect(opportunityApi.batch).toHaveBeenCalledWith('approve', ['i1']))
    expect(await screen.findByText('批准前服务端检查')).toBeInTheDocument()
    expect(screen.getByText('登录态')).toBeInTheDocument()
    expect(screen.getByText('重复检查')).toBeInTheDocument()
    expect(screen.getByText(/收货地址仍需在支付页人工确认/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '确认批准' })).toBeEnabled()

    await userEvent.click(screen.getByRole('button', { name: '确认批准' }))
    await waitFor(() => expect(opportunityApi.batch).toHaveBeenCalledWith(
      'approve', ['i1'], { confirm: true },
    ))
    await waitFor(() => expect(opportunityApi.list).toHaveBeenCalledTimes(2))
  })

  it('查看证据打开抽屉，展示价格样本、卖家维度与风险建议', async () => {
    renderPage()
    await screen.findByText('MacBook Pro 14')
    await userEvent.click(screen.getByRole('button', { name: '查看证据' }))

    expect(await screen.findByText('价格走势')).toBeInTheDocument()
    expect(opportunityApi.detail).toHaveBeenCalledWith('i1')
    expect(screen.getByText(/近 30 天 · 2 个快照/)).toBeInTheDocument()
    expect(screen.getByText(/近 30 天 · 4 个在售样本/)).toBeInTheDocument()
    expect(screen.getByText('卖家四维评分')).toBeInTheDocument()
    expect(screen.getByText(/可进入批量决策/)).toBeInTheDocument()
    expect(screen.getByText('决策轨迹')).toBeInTheDocument()
    expect(screen.getByText('类似商品')).toBeInTheDocument()

    await userEvent.click(screen.getByText('专业度'))
    expect(screen.getByText('在售 3 件')).toBeInTheDocument()
  })
})
