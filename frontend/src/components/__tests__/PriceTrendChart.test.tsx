import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import PriceTrendChart from '../PriceTrendChart'
import { itemApi, type PriceAlertConfig, type PriceBenchmark, type PriceIntelligence } from '@/api/item'

vi.mock('@/components/charts/EChart', () => ({
  default: ({ option }: { option: unknown }) => (
    <div data-testid="price-chart" data-option={JSON.stringify(option)} />
  ),
}))

function point(id: number, price: number, daysAgo: number, source = 'collect') {
  return {
    id,
    ts: new Date(Date.now() - daysAgo * 86_400_000).toISOString(),
    price,
    source,
    source_label: source === 'detail' ? '详情采集' : '采集',
  }
}

function benchmark(overrides: Partial<PriceBenchmark> = {}): PriceBenchmark {
  return {
    price_type: 'listing',
    price_type_label: '采集价（在售价）',
    tier: 'market',
    label: '市场基准',
    window_days: 30,
    candidate_count: 9,
    matched_count: 8,
    sample_count: 7,
    excluded_count: 1,
    median_price: 3200,
    p25_price: 3100,
    p75_price: 3300,
    min_price: 3000,
    max_price: 3400,
    current_percentile: 20,
    current_vs_median_pct: -6.2,
    updated_at: '2026-11-29T08:00:00',
    confidence: {
      score: 82,
      label: '高',
      summary: '高可信度（82/100）',
      factors: [
        { label: '样本量', points: 14, max_points: 45, detail: '7 个有效在售样本' },
        { label: '新鲜度', points: 25, max_points: 25, detail: '7 天内 25 分' },
        { label: '匹配强度', points: 20, max_points: 20, detail: '同任务或同标题 20 分' },
      ],
    },
    match_summary: {
      task_id: 't1',
      keyword: 'iPhone 14',
      modes: ['same_task'],
      description: '同任务且标题相似，或标题高度相似并共享型号/配置特征；已排除当前商品。',
    },
    outlier_rule: {
      method: 'IQR',
      multiplier: 1.5,
      q1: 3100,
      q3: 3300,
      lower_bound: 2800,
      upper_bound: 3600,
      applied: true,
      explanation: '按 IQR 剔除高于 3600.00 的样本。',
    },
    excluded_samples: [
      { item_id: 'outlier', title: 'iPhone 14 128GB 黑色 异常价', price: 10000, captured_at: '2026-11-29T08:00:00', reason: '高于 IQR 上界 3600.00' },
    ],
    insufficient_reason: null,
    note: '基准来自本机采集的同款/相近配置在售价，不代表平台成交价。',
    ...overrides,
  }
}

function intelligence(overrides: Partial<PriceIntelligence> = {}): PriceIntelligence {
  const points = [point(1, 100, 2), point(2, 90, 1, 'detail')]
  return {
    item_id: 'i1',
    days: 30,
    price_type: 'listing',
    price_type_label: '采集价（在售价）',
    sample_count: 2,
    total_sample_count: 2,
    sufficient: true,
    insufficient_reason: null,
    current_price: points[1],
    range_low: points[1],
    historical_low: points[1],
    psychological_price: 95,
    psychological_price_source: 'task.max_price',
    points,
    drops: [{
      ts: points[1].ts,
      previous_price: 100,
      price: 90,
      drop_amount: 10,
      drop_pct: 0.1,
      source: 'detail',
      source_label: '详情采集',
    }],
    benchmark: benchmark(),
    ...overrides,
  }
}

function alertConfig(overrides: Partial<PriceAlertConfig> = {}): PriceAlertConfig {
  return {
    item_id: 'i1',
    task_id: 't1',
    item_threshold: 0.08,
    task_threshold: 0.1,
    effective_threshold: 0.08,
    source: 'item',
    ...overrides,
  }
}

describe('PriceTrendChart', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(itemApi, 'getPriceAlertConfig').mockResolvedValue(alertConfig())
    vi.spyOn(itemApi, 'updatePriceAlertConfig').mockResolvedValue(alertConfig())
  })

  it('loads the selected task and switches between 7/30/90 day ranges', async () => {
    const spy = vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence())
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    expect(await screen.findByTestId('price-chart')).toBeInTheDocument()
    expect(spy).toHaveBeenCalledWith('i1', 30, 't1')
    expect(screen.getByRole('button', { name: '30 天' })).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(screen.getByRole('button', { name: '90 天' }))

    await waitFor(() => expect(spy).toHaveBeenCalledWith('i1', 90, 't1'))
    expect(screen.getByRole('button', { name: '90 天' })).toHaveAttribute('aria-pressed', 'true')
  })

  it('shows an explicit insufficient-sample state without rendering a chart', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence({
      sample_count: 1,
      total_sample_count: 1,
      sufficient: false,
      insufficient_reason: '样本不足：当前区间仅有 1 个采集点。',
      points: [point(1, 100, 1)],
      current_price: point(1, 100, 1),
      range_low: null,
      historical_low: null,
      drops: [],
    }))
    render(<PriceTrendChart itemId="i1" />)

    expect(await screen.findByText(/样本不足/)).toBeInTheDocument()
    expect(screen.queryByTestId('price-chart')).not.toBeInTheDocument()
  })

  it('labels listing prices and exposes psychological price, lows, and snapshot sources', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence({
      total_sample_count: 3,
      historical_low: point(0, 60, 100),
    }))
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    expect(await screen.findByTestId('price-chart')).toBeInTheDocument()
    const option = JSON.parse(screen.getByTestId('price-chart').getAttribute('data-option') ?? '{}')
    expect(option.yAxis.min).toBe(60)
    expect(option.grid.right).toBeGreaterThanOrEqual(100)
    expect(screen.getAllByText('采集价（在售价）').length).toBeGreaterThan(0)
    expect(screen.getByText(/心理价/)).toBeInTheDocument()
    expect(screen.getByText(/历史最低/)).toBeInTheDocument()
    expect(screen.getByText('快照来源（2）')).toBeInTheDocument()
    expect(screen.getByText('详情采集')).toBeInTheDocument()
  })

  it('shows market benchmark statistics, confidence, and explainable exclusions', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence())
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    const region = within(await screen.findByRole('region', { name: '市场基准' }))
    expect(region.getByText('市场基准（中位价）')).toBeInTheDocument()
    expect(region.getByText('¥3200.00')).toBeInTheDocument()
    expect(region.getByText('7 / 8 / 1')).toBeInTheDocument()
    expect(region.getByText('20.0%')).toBeInTheDocument()
    expect(region.getByText('高可信度（82/100）')).toBeInTheDocument()
    expect(region.getByText(/不代表平台成交价/)).toBeInTheDocument()
    expect(region.getByText(/按 IQR 剔除/)).toBeInTheDocument()
    expect(region.getByText('高于 IQR 上界 3600.00')).toBeInTheDocument()
  })

  it('marks fewer than five benchmark samples as a reference price', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence({
      benchmark: benchmark({
        tier: 'reference',
        label: '参考价',
        sample_count: 4,
        matched_count: 4,
        excluded_count: 0,
        median_price: 3050,
        p25_price: 3000,
        p75_price: 3100,
        confidence: {
          score: 49,
          label: '低',
          summary: '低可信度（49/100）',
          factors: [],
        },
        outlier_rule: {
          method: 'IQR',
          multiplier: 1.5,
          q1: null,
          q3: null,
          lower_bound: null,
          upper_bound: null,
          applied: false,
          explanation: '有效正价样本少于 5 个，本轮不执行离群剔除。',
        },
        excluded_samples: [],
        insufficient_reason: '有效样本不足：当前仅有 4 个同款/相近配置在售样本，按参考价展示。',
      }),
    }))
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    const region = within(await screen.findByRole('region', { name: '市场基准' }))
    expect(region.getByText('参考价（中位价）')).toBeInTheDocument()
    expect(region.getByText(/按参考价展示/)).toBeInTheDocument()
    expect(region.getByText('低可信度（49/100）')).toBeInTheDocument()
  })

  it('keeps load errors distinct from insufficient samples', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockRejectedValue(new Error('boom'))
    render(<PriceTrendChart itemId="i1" />)

    expect(await screen.findByText('价格走势加载失败')).toBeInTheDocument()
    expect(screen.queryByText(/样本不足/)).not.toBeInTheDocument()
  })

  it('loads task alert settings and shows task/effective thresholds and inheritance source', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence())
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    const settings = within(await screen.findByTestId('price-alert-settings'))
    expect(itemApi.getPriceAlertConfig).toHaveBeenCalledWith('i1', 't1')
    expect(settings.getByText('任务阈值')).toBeInTheDocument()
    expect(settings.getByText('10%')).toBeInTheDocument()
    expect(settings.getByText('当前生效阈值')).toBeInTheDocument()
    expect(settings.getByText('8%')).toBeInTheDocument()
    expect(settings.getByText('继承来源')).toBeInTheDocument()
    expect(settings.getByText('商品覆盖')).toBeInTheDocument()
    expect(settings.getByRole('spinbutton', { name: '商品降价阈值（百分比）' })).toHaveValue('8.0')
  })

  it('does not load or render alert settings without a task', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence())
    render(<PriceTrendChart itemId="i1" />)

    expect(await screen.findByTestId('price-chart')).toBeInTheDocument()
    expect(screen.queryByTestId('price-alert-settings')).not.toBeInTheDocument()
    expect(itemApi.getPriceAlertConfig).not.toHaveBeenCalled()
  })

  it('saves an item override with percentage converted to a decimal threshold', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence())
    vi.mocked(itemApi.updatePriceAlertConfig).mockResolvedValue(alertConfig({
      item_threshold: 0.125,
      effective_threshold: 0.125,
    }))
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    const input = await screen.findByRole('spinbutton', { name: '商品降价阈值（百分比）' })
    fireEvent.change(input, { target: { value: '12.5' } })
    fireEvent.click(screen.getByRole('button', { name: '保存提醒' }))

    await waitFor(() => expect(itemApi.updatePriceAlertConfig).toHaveBeenCalledWith('i1', 't1', 0.125))
    expect(await screen.findByText('降价提醒已保存')).toBeInTheDocument()
    expect(input).toHaveValue('12.5')
  })

  it('clears an item override and falls back to the task threshold', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence())
    vi.mocked(itemApi.updatePriceAlertConfig).mockResolvedValue(alertConfig({
      item_threshold: null,
      effective_threshold: 0.1,
      source: 'task',
    }))
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    fireEvent.click(await screen.findByRole('button', { name: '沿用任务阈值' }))

    await waitFor(() => expect(itemApi.updatePriceAlertConfig).toHaveBeenCalledWith('i1', 't1', null))
    expect(await screen.findByText('已沿用任务阈值')).toBeInTheDocument()
    expect(screen.getByRole('spinbutton', { name: '商品降价阈值（百分比）' })).toHaveValue('')
    expect(screen.getAllByText('任务阈值').length).toBeGreaterThan(0)
    expect(screen.queryByText('默认阈值')).not.toBeInTheDocument()
  })

  it('shows alert configuration load errors and retries the request', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence())
    vi.mocked(itemApi.getPriceAlertConfig).mockRejectedValueOnce(new Error('boom'))
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    expect(await screen.findByText('降价提醒配置加载失败')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /重\s*试/ }))

    expect(await screen.findByText('任务阈值')).toBeInTheDocument()
    expect(itemApi.getPriceAlertConfig).toHaveBeenCalledTimes(2)
  })

  it('keeps save errors visible instead of reporting a successful override', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockResolvedValue(intelligence())
    vi.mocked(itemApi.updatePriceAlertConfig).mockRejectedValue(new Error('boom'))
    render(<PriceTrendChart itemId="i1" taskId="t1" />)

    fireEvent.click(await screen.findByRole('button', { name: '保存提醒' }))

    expect(await screen.findByText('降价提醒保存失败，请稍后重试')).toBeInTheDocument()
    expect(screen.queryByText('降价提醒已保存')).not.toBeInTheDocument()
  })
})
