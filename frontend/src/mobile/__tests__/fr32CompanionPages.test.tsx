// FR-32 移动 PWA 伴随端核心页（T06800）
// 覆盖：机会卡渲染 + 关键动作（approve 与桌面同 batch 通道）、
// ?focus 深链定位高亮、审批两段式确认、账号告警异常置顶、路由可达性。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

const mockList = vi.fn()
const mockBatch = vi.fn()
vi.mock('@/api/opportunity', () => ({
  opportunityApi: { list: (...a: any[]) => mockList(...a), batch: (...a: any[]) => mockBatch(...a) },
}))

const mockInboxList = vi.fn()
const mockAct = vi.fn()
const mockMarkRead = vi.fn()
vi.mock('@/api/inbox', () => ({
  inboxApi: {
    list: (...a: any[]) => mockInboxList(...a),
    act: (...a: any[]) => mockAct(...a),
    markRead: (...a: any[]) => mockMarkRead(...a),
  },
}))

const mockMatrix = vi.fn()
vi.mock('@/api/auth', () => ({
  authApi: { getAccountMatrix: () => mockMatrix() },
}))

import MobileOpportunities from '../pages/Opportunities'
import MobileInbox from '../pages/Inbox'
import MobileAccounts from '../pages/Accounts'

const opportunity = (over: Record<string, unknown> = {}) => ({
  item_id: 'i1', title: 'iPhone 15 95新', price: 3000, thumb_url: null,
  region: '杭州', want_cnt: 1, view_cnt: 10, first_seen: null, last_seen: null,
  age_days: 0, task_id: 't1', task_name: '手机任务', target_price: 2500,
  estimated_saving: 500, score: 88, risk_level: 'low', status: 'pending',
  status_label: '待处理', status_reason: '分高', override_status: null,
  override_note: null, decision: null, sort_factors: {}, ...over,
})

const inboxItem = (over: Record<string, unknown> = {}) => ({
  id: 'n1', item_key: 'k1', type: 'approval', type_label: '审批',
  priority: 'critical', priority_label: '紧急', title: '确认购买 iPhone',
  body: '价格低于基准 20%', source: 'buy', source_label: '抢单',
  ref_type: 'item', ref_id: 'i1', deep_link: '/opportunities?focus=i1',
  status: 'open', read_at: null, acted_at: null, created_at: '2026-11-30T00:00:00Z',
  unread: true, actions: [
    { action: 'approve', label: '通过', danger: true, confirmation: 'single',
      requires_confirmation: true, enabled: true, disabled_reason: null },
  ], ...over,
})

const accountRow = (over: Record<string, unknown> = {}) => ({
  user_id: 'u1', nickname: '号1', custom_alias: '', status: 'active', online: true,
  is_current: true, last_active_at: null, last_login_at: null,
  cookie: { count: 5, age_days: 1, expired_count: 0 },
  last_success_at: null, bound_tasks: [], proxy: { total: 0, active: 0, disabled: 0, note: '' },
  risk_tags: [], health: { score: 90, reasons: [] }, ...over,
})

beforeEach(() => {
  vi.clearAllMocks()
  // jsdom 不实现 scrollIntoView，深链定位用例需要桩
  Element.prototype.scrollIntoView = vi.fn()
})

describe('移动端机会卡页', () => {
  it('渲染队列并提供与桌面一致的关键动作', async () => {
    mockList.mockResolvedValue({ items: [opportunity()], total: 1, counts: {} })
    mockBatch.mockResolvedValue({ ok: true, items: [] })
    render(<MemoryRouter initialEntries={['/m/opportunities/']}><Routes>
      <Route path="/m/opportunities/" element={<MobileOpportunities />} />
    </Routes></MemoryRouter>)
    expect(await screen.findByText('iPhone 15 95新')).toBeInTheDocument()
    // antd 双汉字按钮自动插空格（通 过），用 role + 宽松匹配
    fireEvent.click(screen.getByRole('button', { name: /通\s*过/ }))
    await waitFor(() => expect(mockBatch).toHaveBeenCalledWith('approve', ['i1'], { confirm: true }))
  })

  it('?focus 深链定位对应机会卡', async () => {
    mockList.mockResolvedValue({ items: [opportunity(), opportunity({ item_id: 'i2', title: 'iPad' })], total: 2, counts: {} })
    render(<MemoryRouter initialEntries={['/m/opportunities/?focus=i2']}><Routes>
      <Route path="/m/opportunities/" element={<MobileOpportunities />} />
    </Routes></MemoryRouter>)
    const card = await screen.findByTestId('m-opportunity-i2')
    // 高亮 outline 加在包裹 Card 上（testid div 的内层祖先），沿祖先链找带 outline 样式的节点
    expect(card.closest('[style*="outline"]')).not.toBeNull()
  })

  it('加载失败显示错误与重试', async () => {
    mockList.mockRejectedValue(new Error('boom'))
    render(<MemoryRouter><MobileOpportunities /></MemoryRouter>)
    expect(await screen.findByText('机会队列加载失败')).toBeInTheDocument()
  })
})

describe('移动端审批页', () => {
  it('审批卡片展示并可两段式确认执行', async () => {
    mockInboxList.mockResolvedValue({
      items: [inboxItem()], total: 1, counts: { total: 1, unread: 1, by_type: {}, by_priority: {} },
    })
    mockAct.mockResolvedValueOnce({
      ok: false, status: 'confirmation_required', requires_confirmation: true,
      confirmation_token: 'tk1', action: 'approve', action_label: '通过',
      item_id: 'n1', message: '需要确认',
    }).mockResolvedValueOnce({
      ok: true, status: 'success', requires_confirmation: false, action: 'approve',
      action_label: '通过', item_id: 'n1', message: '已通过',
    })
    render(<MemoryRouter><MobileInbox /></MemoryRouter>)
    fireEvent.click(await screen.findByRole('button', { name: /通\s*过/ }))
    // danger 动作先弹确认框
    fireEvent.click(await screen.findByText('确认执行'))
    await waitFor(() => expect(mockAct).toHaveBeenCalledTimes(2))
    expect(mockAct.mock.calls[0][1]).toMatchObject({ action: 'approve', confirm: false })
    expect(mockAct.mock.calls[1][1]).toMatchObject({ action: 'approve', confirm: true, confirmation_token: 'tk1' })
  })

  it('空审批显示空态', async () => {
    mockInboxList.mockResolvedValue({ items: [], total: 0, counts: { total: 0, unread: 0, by_type: {}, by_priority: {} } })
    render(<MemoryRouter><MobileInbox /></MemoryRouter>)
    expect(await screen.findByText('收件箱已清空')).toBeInTheDocument()
  })
})

describe('移动端账号告警页', () => {
  it('异常账号置顶于正常账号之前', async () => {
    mockMatrix.mockResolvedValue({
      accounts: [
        accountRow(),
        accountRow({ user_id: 'u2', nickname: '号2', status: 'expired', online: false,
          health: { score: 10, reasons: [{ key: 'cookie', label: 'Cookie 过期', score: 0, max: 40, detail: '' }] } }),
      ],
      summary: { total: 2, online: 1, expired: 1, disabled: 0, runnable: 1 },
      generated_at: '2026-11-30T00:00:00Z',
    })
    render(<MemoryRouter><MobileAccounts /></MemoryRouter>)
    await screen.findByTestId('m-accounts-summary')
    const cards = document.querySelectorAll('[data-testid^="m-account-"]')
    expect(cards[0].getAttribute('data-testid')).toBe('m-account-u2')
    expect(screen.getByText('Cookie 过期')).toBeInTheDocument()
  })
})
