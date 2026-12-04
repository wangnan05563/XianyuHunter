import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ThemeProvider } from '../../../../contexts/ThemeContext'

vi.mock('../../../../components/charts/EChart', () => ({ default: () => <div data-testid="mock-echart" /> }))

import EvalFunnelCard from '../EvalFunnelCard'

const DATA = {
  stages: [
    { key: 'collected', label: '采集', count: 1000, pct_of_first: 100, pct_of_prev: 100 },
    { key: 'evaluated', label: '已评估', count: 800, pct_of_first: 80, pct_of_prev: 80 },
    { key: 'passed', label: '评估通过', count: 400, pct_of_first: 40, pct_of_prev: 50 },
    { key: 'triggered', label: '触发抢单', count: 200, pct_of_first: 20, pct_of_prev: 50 },
    { key: 'success', label: '抢单成功', count: 100, pct_of_first: 10, pct_of_prev: 50 },
  ],
  metrics: { hit_rate: 50, false_positive_rate: 20, conversion_rate: 50, avg_eval_ms: 120 },
}

const onRangeChange = vi.fn()

const wrap = (node: React.ReactNode) => render(<ThemeProvider>{node}</ThemeProvider>)

describe('评估漏斗卡片', () => {
  beforeEach(() => onRangeChange.mockReset())

  it('有数据时渲染漏斗、图例与关键指标', () => {
    wrap(<EvalFunnelCard data={DATA as never} loading={false} rangeDays={7} onRangeChange={onRangeChange} />)
    expect(screen.getByText('评估漏斗与命中率')).toBeInTheDocument()
    expect(screen.getByTestId('mock-echart')).toBeInTheDocument()
    expect(screen.getByText('命中率')).toBeInTheDocument()
    expect(screen.getAllByText('占上一阶段 50%').length).toBeGreaterThan(0)
  })

  it('切换时间范围与错误态', () => {
    wrap(<EvalFunnelCard data={null} loading={false} rangeDays={7} onRangeChange={onRangeChange} error onRetry={() => {}} />)
    fireEvent.click(screen.getByText('30天'))
    expect(onRangeChange).toHaveBeenCalledWith(30)
    expect(screen.getAllByText(/评估漏斗/).length).toBeGreaterThan(0)
  })
})
