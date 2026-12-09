import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App as AntdApp } from 'antd'
import { MemoryRouter } from 'react-router-dom'

const diagApi = vi.hoisted(() => ({
  getProfiles: vi.fn(), run: vi.fn(), getHistory: vi.fn(),
}))

vi.mock('../../../api/diagnostics', () => ({ diagnosticsApi: diagApi }))

import DiagnosticsPanel from '../DiagnosticsPanel'
import type { DiagProfilesResult, DiagRunResult } from '../../../api/diagnostics'

const profilesFixture = (): DiagProfilesResult => ({
  user_id: 'u1',
  profiles: {
    file: {
      exists: true, path: 'cookies_u1.json',
      mtime: new Date(Date.now() - 30 * 3600 * 1000).toISOString(),
      count: 12, missing_key: [], token: { found: true, age_seconds: 3600, expired: true },
    },
    db: { count: 10, latest_updated_at: new Date().toISOString(), latest_age_sec: 20, missing_key: [] },
    session: { exists: true, status: 'expired', last_login_age_sec: 7200, last_active_age_sec: 7200 },
    layers: null,
  },
  issues: [
    { code: 'session_expired', severity: 'critical', profile: 'session', reason: '账号状态：登录过期', self_healable: true, step: 'relogin', next_step: '重新扫码登录' },
    { code: 'token_stale', severity: 'warning', profile: 'file', reason: '_m_h5_tk 已超 20 分钟 TTL', self_healable: true, step: 'token_renew', next_step: '执行自愈续期' },
    { code: 'layers_unknown', severity: 'info', profile: 'layers', reason: '浏览器 Cookie 层状态不可得（未启动采集会话）', self_healable: false, step: null, next_step: '先启动采集会话' },
  ],
  summary: { issue_count: 3, critical: 1, self_healable: 2 },
})

const runFixture = (): DiagRunResult => ({
  version: 'fr16-v1',
  user_id: 'u1',
  generated_at: new Date().toISOString(),
  heal: true,
  profiles: profilesFixture().profiles,
  issues: profilesFixture().issues,
  steps: [
    { step: 'token_renew', label: '续期 MTOP token', status: 'passed', detail: '已在事件循环中调度，结果以会话审计事件为准', duration_ms: 12.5 },
    { step: 'relogin', label: '触发自动重登', status: 'failed', detail: '自动重登未触发：冷却未到期或自愈次数已达上限', duration_ms: 1.2 },
  ],
  summary: { issue_count: 3, critical: 1, self_healable: 2, steps_passed: 1, steps_failed: 1, can_run: false },
  next_steps: ['先启动采集会话'],
})

function renderPanel() {
  return render(
    <AntdApp>
      <MemoryRouter>
        <DiagnosticsPanel />
      </MemoryRouter>
    </AntdApp>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  diagApi.getProfiles.mockResolvedValue(profilesFixture())
  diagApi.getHistory.mockResolvedValue({ runs: [] })
  diagApi.run.mockResolvedValue(runFixture())
})

describe('FR-16 统一诊断与自愈面板', () => {
  it('聚合展示多档案 freshness 与问题清单', async () => {
    renderPanel()
    expect(await screen.findByText('统一诊断与自愈')).toBeInTheDocument()
    // 等 load() 完成（profiles 渲染后 loading 才收敛）
    expect(await screen.findByText('诊断账号：u1', {}, { timeout: 5000 })).toBeInTheDocument()
    // 四档案新鲜度标签（30h → 天级口径；会话 2 小时 → 小时级）
    expect(screen.getByText(/CookieStore 档案：1\.[23] 天前/)).toBeInTheDocument()
    expect(screen.getByText('登录会话：2.0 小时前')).toBeInTheDocument()
    expect(screen.getByText('浏览器 Cookie 层：不可得')).toBeInTheDocument()
    // 问题清单：可自愈标记 + 不可自愈给下一步
    expect(screen.getByText('_m_h5_tk 已超 20 分钟 TTL')).toBeInTheDocument()
    expect(screen.getAllByText('可自愈')).toHaveLength(2)
    expect(screen.getByText('下一步：先启动采集会话')).toBeInTheDocument()
  })

  it('「诊断并自愈」按 heal=true 执行并展示步骤与结果', async () => {
    renderPanel()
    await screen.findByText('诊断账号：u1', {}, { timeout: 5000 })
    await userEvent.click(screen.getByRole('button', { name: /诊断并自愈/ }))
    await waitFor(() => expect(diagApi.run).toHaveBeenCalledWith(true))
    // 自愈有步骤与结果：成功/失败状态、可读失败原因、耗时
    expect(await screen.findByText('自愈步骤（本次）')).toBeInTheDocument()
    expect(screen.getByText('已在事件循环中调度，结果以会话审计事件为准')).toBeInTheDocument()
    expect(screen.getByText('自动重登未触发：冷却未到期或自愈次数已达上限')).toBeInTheDocument()
    expect(screen.getByText('12.5 ms')).toBeInTheDocument()
    // 失败与不可自愈 → 下一步
    expect(screen.getByText('需要你的下一步')).toBeInTheDocument()
    expect(screen.getByText('先启动采集会话')).toBeInTheDocument()
  })

  it('「只诊断」不触发自愈步骤', async () => {
    diagApi.run.mockResolvedValue({ ...runFixture(), heal: false, steps: [], next_steps: [] })
    renderPanel()
    await screen.findByText('诊断账号：u1', {}, { timeout: 5000 })
    await userEvent.click(await screen.findByRole('button', { name: /只诊断/ }))
    await waitFor(() => expect(diagApi.run).toHaveBeenCalledWith(false))
    expect(screen.queryByText('自愈步骤（本次）')).not.toBeInTheDocument()
  })

  it('审计历史可在折叠区回溯每次自愈过程', async () => {
    diagApi.getHistory.mockResolvedValue({
      runs: [{
        generated_at: '2026-11-30T10:00:00', user_id: 'u1', heal: true,
        summary: { issue_count: 2, critical: 0, self_healable: 2, steps_passed: 1, steps_failed: 1 },
        steps: [{ step: 'token_renew', status: 'passed', detail: 'ok' }],
        event_created_at: '2026-11-30 10:00:01',
      }],
    })
    renderPanel()
    expect(await screen.findByText('诊断账号：u1', {}, { timeout: 5000 })).toBeInTheDocument()
    const collapseTitle = await screen.findByText('自愈审计历史（近 1 次）')
    await userEvent.click(collapseTitle)
    expect(await screen.findByText('token_renew：passed')).toBeInTheDocument()
  })
})
