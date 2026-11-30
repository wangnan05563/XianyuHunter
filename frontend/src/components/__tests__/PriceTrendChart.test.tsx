import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import PriceTrendChart from '../PriceTrendChart'
import { itemApi, type PriceIntelligence } from '@/api/item'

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
    ...overrides,
  }
}

describe('PriceTrendChart', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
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
    expect(screen.getByText('采集价（在售价）')).toBeInTheDocument()
    expect(screen.getByText(/心理价/)).toBeInTheDocument()
    expect(screen.getByText(/历史最低/)).toBeInTheDocument()
    expect(screen.getByText('快照来源（2）')).toBeInTheDocument()
    expect(screen.getByText('详情采集')).toBeInTheDocument()
  })

  it('keeps load errors distinct from insufficient samples', async () => {
    vi.spyOn(itemApi, 'priceIntelligence').mockRejectedValue(new Error('boom'))
    render(<PriceTrendChart itemId="i1" />)

    expect(await screen.findByText('价格走势加载失败')).toBeInTheDocument()
    expect(screen.queryByText(/样本不足/)).not.toBeInTheDocument()
  })
})
