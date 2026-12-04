import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'

const mocks = vi.hoisted(() => ({
  configGet: vi.fn(),
  histogram: vi.fn(),
}))

vi.mock('../../../components/charts/EChart', () => ({ default: () => null }))
vi.mock('../../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api')>()
  return {
    ...actual,
    configApi: { ...actual.configApi, get: mocks.configGet },
    priceApi: { ...actual.priceApi, histogram: mocks.histogram },
  }
})

import PriceStrategy from '../PriceStrategy'
import SearchConfig from '../SearchConfig'
import NotifierChannels from '../NotifierChannels'
import BuyerStrategy from '../BuyerStrategy'
import { useConfigStore } from '../../../stores/configStore'
import { makeAppConfig } from './pageFixtures'

const HISTOGRAM = {
  bins: [
    { min: 100, max: 200, count: 3 },
    { min: 200, max: null, count: 2 },
  ],
  summary: {
    count: 5, min: 100, max: 400, mean: 220, median: 200, p25: 150, p75: 300,
    compare: { yesterday: 210, last7d: 215, last30d: 220, diff_pct: 2.1 },
    task_price_range: { min_price: 200, max_price: 800 },
  },
}

beforeEach(() => {
  const config = makeAppConfig()
  mocks.configGet.mockReset().mockResolvedValue(config)
  mocks.histogram.mockReset().mockResolvedValue(HISTOGRAM)
  useConfigStore.setState({
    config,
    original: structuredClone(config),
    loading: false,
    error: null,
  })
})

describe('桌面配置页首屏渲染', () => {
  it('价格策略页渲染表单与直方图', async () => {
    render(<AntApp><PriceStrategy /></AntApp>)
    await waitFor(() => expect(screen.getByTestId('price-strategy-page')).toBeInTheDocument())
    await waitFor(() => expect(mocks.histogram).toHaveBeenCalled())
    expect(screen.getByText('价格策略')).toBeInTheDocument()
  })

  it('搜索参数页渲染表单', async () => {
    render(<AntApp><SearchConfig /></AntApp>)
    await waitFor(() => expect(screen.getByTestId('search-config-header')).toBeInTheDocument())
    expect(screen.getByText('搜索参数')).toBeInTheDocument()
  })

  it('通知渠道页渲染渠道卡与静默时段', async () => {
    render(<AntApp><NotifierChannels /></AntApp>)
    await waitFor(() => expect(screen.getByTestId('notifier-config-header')).toBeInTheDocument())
    expect(screen.getByText('通知渠道')).toBeInTheDocument()
    expect(screen.getByText(/静默时段/)).toBeInTheDocument()
  })

  it('抢单策略页渲染买家与账号轮换配置', async () => {
    render(<AntApp><BuyerStrategy /></AntApp>)
    await waitFor(() => expect(screen.getByTestId('buyer-strategy-header')).toBeInTheDocument())
    expect(screen.getByText('抢单策略')).toBeInTheDocument()
  })
})
