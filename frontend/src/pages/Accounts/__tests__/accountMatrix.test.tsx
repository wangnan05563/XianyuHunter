import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App as AntdApp } from 'antd'
import { MemoryRouter } from 'react-router-dom'

const api = vi.hoisted(() => ({ getAccountMatrix: vi.fn() }))
// FR-16 诊断面板随矩阵页挂载：mock 掉避免真实请求，给一个健康空态
const diagApi = vi.hoisted(() => ({
  getProfiles: vi.fn(), run: vi.fn(), getHistory: vi.fn(),
}))

vi.mock('../../../api/auth', () => ({ authApi: api }))
vi.mock('../../../api/diagnostics', () => ({ diagnosticsApi: diagApi }))

import AccountMatrix from '../AccountMatrix'
import type { AccountMatrixResult, AccountMatrixRow } from '../../../api/auth'

const healthyRow: AccountMatrixRow = {
  user_id: 'u1',
  nickname: '主号',
  custom_alias: '主力',
  status: 'active',
  online: true,
  is_current: true,
  last_active_at: new Date().toISOString(),
  last_login_at: new Date().toISOString(),
  cookie: { count: 12, age_days: 0.5, expired_count: 0, latest_updated_at: new Date().toISOString() },
  last_success_at: new Date().toISOString(),
  bound_tasks: [{ id: 't1', name: '捡漏相机', status: 'running' }],
  proxy: { total: 2, active: 2, disabled: 0, note: '全局轮换池，账号级无独占绑定' },
  risk_tags: [],
  health: {
    score: 100,
    reasons: [
      { key: 'state', label: '账号状态', score: 30, max: 30, detail: '账号状态正常' },
      { key: 'cookie', label: 'Cookie 健康', score: 30, max: 30, detail: '12 条 Cookie 均在有效期内' },
      { key: 'freshness', label: '活跃与成功', score: 20, max: 20, detail: '24 小时内有成功执行' },
      { key: 'risk', label: '风险标签', score: 20, max: 20, detail: '无风险标签' },
    ],
  },
}

const expiredRow: AccountMatrixRow = {
  ...healthyRow,
  user_id: 'u2',
  nickname: '备用号',
  custom_alias: '',
  status: 'expired',
  online: false,
  is_current: false,
  bound_tasks: [],
  risk_tags: ['登录过期', '近期风控拦截'],
  health: { ...healthyRow.health, score: 66 },
}

function matrixFixture(): AccountMatrixResult {
  return {
    accounts: [healthyRow, expiredRow],
    summary: { total: 2, online: 1, expired: 1, disabled: 0, runnable: 2 },
    generated_at: new Date().toISOString(),
  }
}

function renderPage() {
  return render(
    <AntdApp>
      <MemoryRouter>
        <AccountMatrix />
      </MemoryRouter>
    </AntdApp>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  api.getAccountMatrix.mockResolvedValue(matrixFixture())
  diagApi.getProfiles.mockResolvedValue({
    user_id: 'u1',
    profiles: {
      file: { exists: true, path: 'cookies_u1.json', mtime: new Date().toISOString(), count: 12, missing_key: [], token: { found: true, expired: false } },
      db: { count: 12, latest_updated_at: new Date().toISOString(), latest_age_sec: 10, missing_key: [] },
      session: { exists: true, status: 'active', last_login_age_sec: 60, last_active_age_sec: 30 },
      layers: [{ name: 'identity', valid: true }],
    },
    issues: [],
    summary: { issue_count: 0, critical: 0, self_healable: 0 },
  })
  diagApi.getHistory.mockResolvedValue({ runs: [] })
})

describe('FR-15 账号矩阵', () => {
  it('加载后一屏展示七要素列与每账号独立行', async () => {
    renderPage()
    await waitFor(() => expect(api.getAccountMatrix).toHaveBeenCalled())
    for (const title of ['在线状态', '健康分', 'Cookie 年龄', '最近成功', '绑定任务', '代理', '风险标签']) {
      expect(await screen.findByText(title)).toBeInTheDocument()
    }
    expect(screen.getByText('主力')).toBeInTheDocument()
    expect(screen.getByText('备用号')).toBeInTheDocument()
    expect(screen.getByText('当前')).toBeInTheDocument()
    expect(screen.getByText('在线')).toBeInTheDocument()
    expect(screen.getByText('已过期')).toBeInTheDocument()
    expect(screen.getByText('无风险')).toBeInTheDocument()
    expect(screen.getByText('近期风控拦截')).toBeInTheDocument()
    expect(screen.getByText('捡漏相机')).toBeInTheDocument()
    // 代理是全局池摘要，每行同见
    expect(screen.getAllByText('可用 2/2')).toHaveLength(2)
  })

  it('汇总条展示「能跑」判定（健康分≥60）', async () => {
    renderPage()
    expect(await screen.findByText('能跑（健康分≥60）')).toBeInTheDocument()
    expect(screen.getByText('账号总数')).toBeInTheDocument()
  })

  it('健康分可展开查看各维度扣分原因', async () => {
    renderPage()
    await screen.findByText('主力')
    const expander = document.querySelector('.ant-table-row-expand-icon') as HTMLElement
    expect(expander).toBeTruthy()
    await userEvent.click(expander)
    expect(await screen.findByText('账号状态正常')).toBeInTheDocument()
    expect(screen.getByText('12 条 Cookie 均在有效期内')).toBeInTheDocument()
    expect(screen.getByText('24 小时内有成功执行')).toBeInTheDocument()
  })

  it('刷新按钮重新拉取矩阵', async () => {
    renderPage()
    await screen.findByText('主力')
    await userEvent.click(screen.getByRole('button', { name: /刷\s*新/ }))
    await waitFor(() => expect(api.getAccountMatrix).toHaveBeenCalledTimes(2))
  })

  it('接口失败给出可见错误而不是空表黑洞', async () => {
    api.getAccountMatrix.mockRejectedValueOnce(new Error('矩阵接口 500'))
    renderPage()
    expect(await screen.findByText('矩阵接口 500')).toBeInTheDocument()
  })

  it('保留旧风控中心入口（不改生产口径）', async () => {
    renderPage()
    await screen.findByText('主力')
    expect(screen.getByRole('link', { name: '风控中心' })).toHaveAttribute('href', '/anticrawl')
  })
})
