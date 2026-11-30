import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App as AntdApp } from 'antd'
import { MemoryRouter, useLocation } from 'react-router-dom'

const api = vi.hoisted(() => ({
  list: vi.fn(),
  markRead: vi.fn(),
  markReadBatch: vi.fn(),
  markAllRead: vi.fn(),
  act: vi.fn(),
  audit: vi.fn(),
}))

vi.mock('../../../api', () => ({
  inboxApi: api,
}))

import InboxPage from '../index'

const baseItem = {
  id: 'a1',
  item_key: 'notification:1',
  type: 'approval',
  type_label: '待审批',
  priority: 'attention',
  priority_label: '待处理',
  title: 'ThinkPad X1 Carbon 2021 等待批准执行',
  body: '当前价格 ¥5,200；执行前会再次复核登录态、价格与卖家。',
  source: 'opportunity_actions',
  source_label: '机会审批',
  ref_type: 'opportunity',
  ref_id: 'item-1',
  deep_link: '/opportunities?focus=item-1',
  status: 'open',
  read_at: null,
  acted_at: null,
  created_at: '2026-11-29T03:52:00+00:00',
  unread: true,
  age_minutes: 8,
  actions: [
    {
      action: 'approve', label: '批准执行', danger: true, confirmation: 'double',
      requires_confirmation: true, enabled: true, disabled_reason: null,
    },
    {
      action: 'view', label: '查看机会', danger: false, confirmation: 'none',
      requires_confirmation: false, enabled: true, disabled_reason: null,
    },
  ],
} as const

const priceItem = {
  ...baseItem,
  id: 'p1',
  item_key: 'notification:2',
  type: 'price',
  type_label: '价格',
  priority: 'normal',
  priority_label: '进展',
  title: 'ThinkPad X1 降价了',
  source: 'notifications/price',
  source_label: '盯盘提醒',
  ref_type: 'notification',
  ref_id: '2',
  deep_link: '/items?focus=item-1',
  created_at: '2026-11-29T03:26:00+00:00',
  age_minutes: 34,
  actions: [
    {
      action: 'view', label: '查看价格', danger: false, confirmation: 'none',
      requires_confirmation: false, enabled: true, disabled_reason: null,
    },
    {
      action: 'adjust_alert', label: '调整提醒', danger: false, confirmation: 'none',
      requires_confirmation: false, enabled: true, disabled_reason: null,
    },
  ],
} as const

function response(types: string[] = []) {
  const items = types.length ? [baseItem, priceItem].filter((item) => types.includes(item.type)) : [baseItem, priceItem]
  return {
    items,
    groups: items.length
      ? [{ priority: items[0].priority, priority_label: items[0].priority_label, items, total: items.length, unread: items.length }]
      : [],
    total: items.length,
    limit: 100,
    offset: 0,
    counts: {
      total: 2,
      unread: 2,
      by_type: { approval: 1, price: 1, account: 0, execution: 0, weekly: 0 },
      by_priority: { critical: 0, attention: 1, normal: 1, digest: 0 },
    },
    filters: { types: types as never[], read: null, priority: null },
    summary: { pending: 2, processed_today: 1, avg_response_minutes: 12.5, weekly_rate: 82 },
    types: [
      { value: 'approval', label: '待审批', count: 1 },
      { value: 'price', label: '价格', count: 1 },
      { value: 'account', label: '账号', count: 0 },
      { value: 'execution', label: '执行', count: 0 },
      { value: 'weekly', label: '系统周报', count: 0 },
    ],
    priorities: [
      { value: 'critical', label: '紧急', count: 0 },
      { value: 'attention', label: '待处理', count: 1 },
      { value: 'normal', label: '进展', count: 1 },
      { value: 'digest', label: '参考', count: 0 },
    ],
    generated_at: '2026-11-29T04:00:00+00:00',
  }
}

function LocationProbe() {
  const location = useLocation()
  return <span data-testid="location">{location.pathname}{location.search}</span>
}

function renderPage() {
  return render(
    <MemoryRouter initialEntries={['/inbox']}>
      <AntdApp>
        <InboxPage />
        <LocationProbe />
      </AntdApp>
    </MemoryRouter>,
  )
}

describe('InboxPage', () => {
  beforeEach(() => {
    api.list.mockReset()
    api.markRead.mockReset()
    api.markAllRead.mockReset()
    api.act.mockReset()
    api.audit.mockReset()
    api.markRead.mockResolvedValue({ ok: true, updated: 1, requested: 1, notifications: 1 })
    api.markAllRead.mockResolvedValue({ ok: true, updated: 2, notifications: 1 })
    api.act.mockImplementation((id: string, params: { action: string; confirm?: boolean; request_id?: string }) => {
      if (params.action === 'adjust_alert') {
        return Promise.resolve({
          ok: true, status: 'success', requires_confirmation: false,
          action: 'adjust_alert', action_label: '调整提醒', item_id: id,
          message: '已打开降价提醒设置。', trace_id: 'trace-alert',
          result: { deep_link: '/items?task=t1&focus=item-1&days=30&alert=1' }, item_status: 'open',
        })
      }
      if (params.action === 'view') {
        return Promise.resolve({
          ok: true, status: 'success', requires_confirmation: false,
          action: 'view', action_label: '查看价格', item_id: id,
          message: '已打开查看入口。', trace_id: 'trace-view',
          result: { deep_link: '/items?focus=item-1' }, item_status: 'open',
        })
      }
      if (params.confirm) {
        return Promise.resolve({
          ok: true, status: 'success', requires_confirmation: false,
          action: params.action, action_label: '批准执行', item_id: id,
          message: '已批准', trace_id: 'trace-approve', result: {},
          item_status: 'acted',
        })
      }
      return Promise.resolve({
        ok: false, status: 'confirmation_required', requires_confirmation: true,
        confirmation_level: 'double', confirmation_token: 'token-1',
        action: params.action, action_label: '批准执行', item_id: id,
        message: '危险动作需要二次确认。', trace_id: 'trace-pending',
      })
    })
    api.list.mockImplementation((params: { types?: string[] } = {}) => Promise.resolve(response(params.types)))
  })

  it('渲染摘要、优先级分组、来源/时间/深链，点击未读卡片会标记已读并跳转', async () => {
    const user = userEvent.setup()
    renderPage()

    expect(await screen.findByTestId('inbox-page')).toBeInTheDocument()
    expect(screen.getByText('统一收件箱')).toBeInTheDocument()
    expect(screen.getByText('82%')).toBeInTheDocument()
    expect(screen.getAllByText('待处理').length).toBeGreaterThan(0)
    expect(screen.getByText('机会审批')).toBeInTheDocument()
    expect(screen.getAllByText('查看 →').length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: '批准执行' })).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /未读：ThinkPad X1 Carbon 2021 等待批准执行/ }))
    expect(api.markRead).toHaveBeenCalledWith('a1')
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/opportunities?focus=item-1')
    })
  })

  it('查看动作走动作卡接口并跳转，危险动作先预检再二次确认', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('ThinkPad X1 降价了')

    await user.click(screen.getByRole('button', { name: '查看价格' }))
    expect(api.act).toHaveBeenCalledWith(
      'p1',
      expect.objectContaining({ action: 'view', confirm: false }),
    )
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/items?focus=item-1')
    })

    await user.click(screen.getByRole('button', { name: '批准执行' }))
    expect(api.act).toHaveBeenCalledWith(
      'a1',
      expect.objectContaining({ action: 'approve', confirm: false }),
    )
    expect(await screen.findByText('危险动作：将进入真实执行或重启链路，可能产生订单或影响正在运行的任务。请核对价格、账号与任务状态；本次已生成一次性二次确认令牌。')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: '确认执行' }))
    await waitFor(() => {
      expect(api.act).toHaveBeenCalledWith(
        'a1',
        expect.objectContaining({
          action: 'approve', confirm: true, confirmation_token: 'token-1',
        }),
      )
    })
  })

  it('调整提醒动作使用响应中的 deep_link 导航到商品提醒设置', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('ThinkPad X1 降价了')

    await user.click(screen.getByRole('button', { name: '调整提醒' }))

    expect(api.act).toHaveBeenCalledWith(
      'p1',
      expect.objectContaining({ action: 'adjust_alert', confirm: false }),
    )
    await waitFor(() => {
      expect(screen.getByTestId('location')).toHaveTextContent('/items?task=t1&focus=item-1&days=30&alert=1')
    })
  })

  it('按类型筛选会带 type 参数重新请求，且只展示对应分组', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('ThinkPad X1 Carbon 2021 等待批准执行')

    await user.click(screen.getByRole('tab', { name: /价格 1/ }))
    await waitFor(() => {
      expect(api.list).toHaveBeenLastCalledWith(expect.objectContaining({ types: ['price'] }))
    })
    expect(screen.getByText('ThinkPad X1 降价了')).toBeInTheDocument()
    expect(screen.queryByText('ThinkPad X1 Carbon 2021 等待批准执行')).not.toBeInTheDocument()
  })

  it('全部已读会调用 read_all 并刷新列表', async () => {
    const user = userEvent.setup()
    renderPage()
    await screen.findByText('ThinkPad X1 Carbon 2021 等待批准执行')

    await user.click(screen.getByRole('button', { name: /全部已读/ }))
    expect(api.markAllRead).toHaveBeenCalledTimes(1)
    await waitFor(() => {
      expect(api.list).toHaveBeenCalledTimes(2)
    })
  })
})
