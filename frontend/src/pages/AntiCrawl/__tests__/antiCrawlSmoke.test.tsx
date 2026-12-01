import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { ThemeProvider } from '../../../contexts/ThemeContext'

const mocks = vi.hoisted(() => ({
  checkHealth: vi.fn(),
  getStrategy: vi.fn(),
  getSessionStatus: vi.fn(),
  getFingerprint: vi.fn(),
  getFreqStats: vi.fn(),
  getCookieLayers: vi.fn(),
  initialize: vi.fn(),
}))

vi.mock('../../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api')>()
  return {
    ...actual,
    anticrawlApi: {
      ...actual.anticrawlApi,
      checkHealth: mocks.checkHealth,
      getStrategy: mocks.getStrategy,
      getSessionStatus: mocks.getSessionStatus,
      getFingerprint: mocks.getFingerprint,
      getFreqStats: mocks.getFreqStats,
      getCookieLayers: mocks.getCookieLayers,
      initialize: mocks.initialize,
    },
  }
})

// FR-17 熔断控制台（CircuitConsole 挂载在 AntiCrawl 页面底部）
vi.mock('../../../api/circuit', () => ({
  circuitApi: {
    getStatus: vi.fn().mockResolvedValue({
      status: 'ok',
      circuit: {
        overall: 'closed',
        triggered_count: 0,
        affected_scopes: [],
        sources: [],
        ramp: { in_ramp: false, remaining_sec: 0, rate_factor: 1.0 },
        generated_at: '2026-12-01T00:00:00Z',
      },
    }),
    getHistory: vi.fn().mockResolvedValue({ items: [], count: 0 }),
    release: vi.fn().mockResolvedValue({ status: 'released', requires_confirmation: false, audit_entries: 0 }),
  },
}))

import AntiCrawl from '../index'

const wrap = (node: React.ReactNode) => render(
  <ThemeProvider>
    <MemoryRouter><AntApp>{node}</AntApp></MemoryRouter>
  </ThemeProvider>,
)

beforeEach(() => {
  mocks.checkHealth.mockReset().mockResolvedValue({
    ok: true, score: 90, cookie_valid: true, api_reachable: true, page_accessible: true,
    waf_status: 'clear', action: 'none', details: {}, is_healthy: true, needs_attention: false,
  })
  mocks.getStrategy.mockReset().mockResolvedValue({
    ok: true, recommended: 'cdp_connect', reason: '系统 Chrome 已登录',
    available_strategies: ['cdp_connect', 'qr_scan'], details: {},
  })
  mocks.getSessionStatus.mockReset().mockResolvedValue({
    ok: true, active: false, strategy: 'cdp_connect', fingerprint_profile: 'default',
    token_age_sec: 0, token_expired: false, health_score: 90, health_action: 'none',
  })
  mocks.getFingerprint.mockReset().mockResolvedValue({
    ok: true, mode: 'cdp', stealth_scripts_count: 3,
    profile: {
      name: 'default', ua: 'Mozilla/5.0', platform: 'Win32', vendor: 'Google',
      hardware_concurrency: 8, device_memory: 8, gpu_vendor: 'Intel',
      gpu_renderer: 'Intel UHD', screen_width: 1920, screen_height: 1080,
      color_depth: 24, pixel_ratio: 1, languages: ['zh-CN'],
    },
  })
  mocks.getFreqStats.mockReset().mockResolvedValue({
    ok: true, total_requests: 100, noise_requests: 20, noise_ratio: 0.2,
    mean_interval: 1.2, median_interval: 1.1, std_interval: 0.3,
  })
  mocks.getCookieLayers.mockReset().mockResolvedValue({
    ok: true,
    layers: {
      identity: { valid: true, cookie_count: 3, last_updated: '2026-11-27' },
      session: { valid: true, cookie_count: 2, last_updated: '2026-11-27' },
      tracking: { valid: false, cookie_count: 0, last_updated: null },
    },
  })
  mocks.initialize.mockReset().mockResolvedValue({ ok: true, strategy: 'cdp_connect', message: 'ok' })
})

describe('反爬控制台首屏', () => {
  it('渲染健康分、策略、指纹与 Cookie 层', async () => {
    wrap(<AntiCrawl />)
    await waitFor(() => expect(screen.getByTestId('anticrawl-page')).toBeInTheDocument())
    await waitFor(() => expect(mocks.getStrategy).toHaveBeenCalled())
    fireEvent.click(screen.getByRole('button', { name: /初始化协调器/ }))
    await waitFor(() => expect(mocks.initialize).toHaveBeenCalled())
    fireEvent.click(screen.getByText('检查'))
    await waitFor(() => expect(mocks.checkHealth).toHaveBeenCalled())
  })
})
