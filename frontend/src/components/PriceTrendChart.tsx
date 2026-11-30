import { useEffect, useMemo, useRef, useState } from 'react'
import { Alert, Button, Empty, InputNumber, Space, Spin, Tag } from 'antd'
import ReactECharts, { type EChartOption } from '@/components/charts/EChart'
import PriceBenchmarkCard from './PriceBenchmarkCard'
import EvidenceCardActions from './EvidenceCardActions'
import { itemApi, type PriceAlertConfig, type PriceIntelligence, type PriceRange } from '../api/item'
import { formatDateTime, formatShortDateTime } from '../utils/timeFormat'

const RANGES: readonly PriceRange[] = [7, 30, 90]
const ALERT_SOURCE_LABELS: Record<PriceAlertConfig['source'], string> = {
  item: '商品覆盖',
  task: '任务阈值',
  default: '默认阈值',
}

function formatPrice(value: number | null | undefined): string {
  return typeof value === 'number' ? `¥${value.toFixed(2)}` : '—'
}

function toPercent(value: number): number {
  return Number((value * 100).toFixed(6))
}

function formatThreshold(value: number | null | undefined): string {
  return typeof value === 'number' ? `${toPercent(value)}%` : '—'
}

export default function PriceTrendChart({
  itemId,
  taskId,
  initialDays,
  autoFocusAlert = false,
}: {
  readonly itemId: string
  readonly taskId?: string
  readonly initialDays?: PriceRange
  readonly autoFocusAlert?: boolean
}) {
  const [days, setDays] = useState<PriceRange>(initialDays ?? 30)
  const [data, setData] = useState<PriceIntelligence | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [alertConfig, setAlertConfig] = useState<PriceAlertConfig | null>(null)
  const [alertConfigLoading, setAlertConfigLoading] = useState(false)
  const [alertConfigError, setAlertConfigError] = useState<string | null>(null)
  const [alertConfigReload, setAlertConfigReload] = useState(0)
  const [thresholdInput, setThresholdInput] = useState<number | null>(null)
  const [thresholdError, setThresholdError] = useState<string | null>(null)
  const [alertSaving, setAlertSaving] = useState(false)
  const [alertSaveError, setAlertSaveError] = useState<string | null>(null)
  const [alertSaveSuccess, setAlertSaveSuccess] = useState<string | null>(null)
  const alertSettingsRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (initialDays) setDays(initialDays)
  }, [initialDays])

  useEffect(() => {
    if (!itemId || !taskId) {
      setAlertConfig(null)
      setAlertConfigLoading(false)
      setAlertConfigError(null)
      setThresholdInput(null)
      setThresholdError(null)
      setAlertSaveError(null)
      setAlertSaveSuccess(null)
      return
    }
    let cancelled = false
    setAlertConfigLoading(true)
    setAlertConfigError(null)
    setThresholdError(null)
    setAlertSaveError(null)
    setAlertSaveSuccess(null)
    itemApi.getPriceAlertConfig(itemId, taskId)
      .then((config) => {
        if (cancelled) return
        setAlertConfig(config)
        setThresholdInput(config.item_threshold == null ? null : toPercent(config.item_threshold))
      })
      .catch(() => {
        if (cancelled) return
        setAlertConfig(null)
        setAlertConfigError('降价提醒配置加载失败')
      })
      .finally(() => {
        if (!cancelled) setAlertConfigLoading(false)
      })
    return () => { cancelled = true }
  }, [itemId, taskId, alertConfigReload])

  useEffect(() => {
    if (!autoFocusAlert || !taskId) return
    const timer = window.setTimeout(() => {
      alertSettingsRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'center' })
    }, 0)
    return () => window.clearTimeout(timer)
  }, [autoFocusAlert, itemId, taskId])

  useEffect(() => {
    setData(null)
    setError(null)
  }, [itemId, taskId])

  useEffect(() => {
    if (!itemId) return
    let cancelled = false
    setLoading(true)
    setError(null)
    itemApi.priceIntelligence(itemId, days, taskId)
      .then((next) => {
        if (!cancelled) setData(next)
      })
      .catch(() => {
        if (!cancelled) setError('价格走势加载失败')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [itemId, days, taskId])

  const persistAlertThreshold = async (threshold: number | null) => {
    if (!itemId || !taskId || !alertConfig) return
    if (threshold !== null && (!Number.isFinite(threshold) || threshold < 0 || threshold >= 100)) {
      setThresholdError('降价阈值需满足 0 ≤ 百分比 < 100')
      return
    }
    setAlertSaving(true)
    setThresholdError(null)
    setAlertSaveError(null)
    setAlertSaveSuccess(null)
    try {
      const config = await itemApi.updatePriceAlertConfig(itemId, taskId, threshold == null ? null : threshold / 100)
      setAlertConfig(config)
      setThresholdInput(config.item_threshold == null ? null : toPercent(config.item_threshold))
      setAlertSaveSuccess(threshold === null ? '已沿用任务阈值' : '降价提醒已保存')
    } catch {
      setAlertSaveError('降价提醒保存失败，请稍后重试')
    } finally {
      setAlertSaving(false)
    }
  }

  const option = useMemo<EChartOption | null>(() => {
    if (!data?.sufficient) return null
    const labels = data.points.map((point) => formatShortDateTime(point.ts, 'month-day-time'))
    const dropIndices = data.drops
      .map((drop) => data.points.findIndex((point) => point.ts === drop.ts && point.price === drop.price))
      .filter((index) => index >= 0)
    const lastPoint = data.points[data.points.length - 1]
    const sameLow = data.range_low && data.historical_low
      && Math.abs(data.range_low.price - data.historical_low.price) < 1e-9
    const markLines: Array<{
      yAxis: number
      label: { formatter: string; fontSize: number }
      lineStyle: { color: string; type: 'dashed' | 'dotted' }
    }> = []
    if (data.psychological_price !== null) {
      markLines.push({
        yAxis: data.psychological_price,
        label: { formatter: `心理价 ${formatPrice(data.psychological_price)}`, fontSize: 10 },
        lineStyle: { color: '#faad14', type: 'dashed' },
      })
    }
    if (data.range_low) {
      markLines.push({
        yAxis: data.range_low.price,
        label: { formatter: `${sameLow ? '区间/历史最低' : '区间最低'} ${formatPrice(data.range_low.price)}`, fontSize: 10 },
        lineStyle: { color: '#52c41a', type: 'dashed' },
      })
    }
    if (data.historical_low && !sameLow) {
      markLines.push({
        yAxis: data.historical_low.price,
        label: { formatter: `历史最低 ${formatPrice(data.historical_low.price)}`, fontSize: 10 },
        lineStyle: { color: '#722ed1', type: 'dotted' },
      })
    }
    const yAxisMin = Math.min(
      ...data.points.map((point) => point.price),
      ...markLines.map((line) => line.yAxis),
    )
    return {
      tooltip: {
        trigger: 'axis',
        formatter: (params: unknown) => {
          const param = (params as Array<{ dataIndex?: number; axisValue?: string }>)[0]
          const point = data.points[param?.dataIndex ?? 0]
          if (!point) return param?.axisValue ?? ''
          return `${formatDateTime(point.ts)}<br/>采集价 ${formatPrice(point.price)}<br/>来源：${point.source_label}`
        },
      },
      grid: { left: 64, right: 112, top: 48, bottom: 48 },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { fontSize: 10 },
      },
      yAxis: { type: 'value', scale: true, min: yAxisMin, axisLabel: { fontSize: 10 } },
      series: [{
        type: 'line',
        data: data.points.map((point) => point.price),
        smooth: false,
        connectNulls: false,
        symbol: 'circle',
        symbolSize: 6,
        lineStyle: { width: 2, color: '#2563EB' },
        itemStyle: { color: '#2563EB' },
        areaStyle: { color: 'rgba(37, 99, 235, 0.08)' },
        markPoint: {
          data: [
            ...dropIndices.map((index) => ({
              coord: [labels[index], data.points[index].price],
              value: '降',
              symbolSize: 30,
              itemStyle: { color: '#ff4d4f' },
              label: { fontSize: 10 },
            })),
            ...(lastPoint ? [{
              coord: [labels[labels.length - 1], lastPoint.price],
              value: formatPrice(lastPoint.price),
              symbolSize: 54,
              itemStyle: { color: '#2563EB' },
              label: { fontSize: 10, fontWeight: 'bold' as const },
            }] : []),
          ],
        },
        markLine: {
          silent: true,
          symbol: 'none',
          data: markLines,
        },
      }],
    }
  }, [data])

  if (!itemId) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="缺少商品 ID" style={{ padding: 16 }} />
  }

  const metrics = data ? [
    { label: '当前采集价', value: formatPrice(data.current_price?.price) },
    { label: '区间最低', value: formatPrice(data.range_low?.price) },
    { label: '历史最低', value: formatPrice(data.historical_low?.price) },
    { label: '心理价（任务上限）', value: formatPrice(data.psychological_price) },
  ] : []

  return (
    <div style={{ padding: '8px 4px' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <Space wrap>
          <strong>价格走势</strong>
          <Tag color="blue">采集价（在售价）</Tag>
          {loading && <Spin size="small" />}
        </Space>
        <Space size={4}>
          {RANGES.map((range) => (
            <Button
              key={range}
              size="small"
              type={days === range ? 'primary' : 'default'}
              aria-pressed={days === range}
              onClick={() => setDays(range)}
            >
              {range} 天
            </Button>
          ))}
        </Space>
      </div>

      {taskId && (
        <div
          ref={alertSettingsRef}
          id={`price-alert-settings-${itemId}`}
          data-testid="price-alert-settings"
          data-item-id={itemId}
          style={{ margin: '12px 0', padding: 12, border: '1px solid var(--xh-border-secondary, #f0f0f0)', borderRadius: 8, background: 'var(--xh-bg-container, #fff)' }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
            <strong>降价提醒</strong>
            {alertConfigLoading && <Space size={6}><Spin size="small" /><span style={{ fontSize: 12, color: '#666' }}>加载中…</span></Space>}
          </div>

          {alertConfigError ? (
            <Alert
              type="error"
              showIcon
              message={alertConfigError}
              action={<Button size="small" onClick={() => setAlertConfigReload((value) => value + 1)}>重试</Button>}
            />
          ) : alertConfig ? (
            <>
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(130px, 1fr))', gap: 8, marginBottom: 10 }}>
                <div>
                  <div style={{ fontSize: 12, color: '#666' }}>任务阈值</div>
                  <div style={{ fontWeight: 600 }}>{formatThreshold(alertConfig.task_threshold)}</div>
                </div>
                <div>
                  <div style={{ fontSize: 12, color: '#666' }}>当前生效阈值</div>
                  <div style={{ fontWeight: 600 }}>{formatThreshold(alertConfig.effective_threshold)}</div>
                </div>
                <div>
                  <div style={{ fontSize: 12, color: '#666' }}>继承来源</div>
                  <Tag color={alertConfig.source === 'item' ? 'blue' : alertConfig.source === 'task' ? 'green' : 'default'}>
                    {ALERT_SOURCE_LABELS[alertConfig.source]}
                  </Tag>
                </div>
              </div>

              <Space.Compact style={{ width: 180 }}>
                <InputNumber
                  aria-label="商品降价阈值（百分比）"
                  min={0}
                  max={99.99}
                  step={0.1}
                  value={thresholdInput}
                  disabled={alertConfigLoading || alertSaving}
                  placeholder={`沿用任务阈值（${formatThreshold(alertConfig.task_threshold)}）`}
                  onChange={(value) => {
                    setThresholdInput(value)
                    setThresholdError(null)
                    setAlertSaveError(null)
                    setAlertSaveSuccess(null)
                  }}
                  style={{ width: '100%' }}
                />
                <div className="ant-input-number-group-addon" style={{ display: 'flex', alignItems: 'center', padding: '0 11px', background: 'var(--xh-bg-spotlight, rgba(0,0,0,0.06))', border: '1px solid var(--xh-border-color, #d9d9d9)', borderLeft: 'none', borderRadius: '0 6px 6px 0' }}>
                  %
                </div>
              </Space.Compact>

              <Space wrap style={{ marginTop: 8 }}>
                <Button type="primary" size="small" loading={alertSaving} disabled={alertConfigLoading} onClick={() => void persistAlertThreshold(thresholdInput)}>
                  保存提醒
                </Button>
                <Button
                  size="small"
                  loading={alertSaving}
                  disabled={alertConfigLoading || alertConfig.item_threshold == null}
                  onClick={() => void persistAlertThreshold(null)}
                >
                  沿用任务阈值
                </Button>
              </Space>

              {thresholdError && <Alert type="error" showIcon message={thresholdError} style={{ marginTop: 8 }} />}
              {alertSaveError && <Alert type="error" showIcon message={alertSaveError} style={{ marginTop: 8 }} />}
              {alertSaveSuccess && <Alert type="success" showIcon message={alertSaveSuccess} style={{ marginTop: 8 }} />}
            </>
          ) : alertConfigLoading ? null : (
            <Alert type="info" showIcon message="暂无降价提醒配置" />
          )}
        </div>
      )}

      {data && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(120px, 1fr))', gap: 8, margin: '12px 0' }}>
          {metrics.map((metric) => (
            <div key={metric.label} style={{ padding: '8px 10px', background: '#fafafa', borderRadius: 6 }}>
              <div style={{ fontSize: 12, color: '#666' }}>{metric.label}</div>
              <div style={{ fontSize: 16, fontWeight: 600 }}>{metric.value}</div>
            </div>
          ))}
        </div>
      )}

      {data && (
        <div style={{ marginBottom: 12 }}>
          <PriceBenchmarkCard benchmark={data.benchmark} />
          <div style={{ marginTop: 8 }}>
            <EvidenceCardActions itemId={itemId} taskId={taskId} days={days} />
          </div>
        </div>
      )}

      {error && (
        <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />
      )}

      {!data && loading && (
        <div style={{ textAlign: 'center', padding: 24 }}><Spin /></div>
      )}

      {!data && !loading && error && (
        <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂时无法获取价格走势" style={{ padding: 16 }} />
      )}

      {data && !data.sufficient && (
        <Alert type="warning" showIcon message={data.insufficient_reason ?? '样本不足'} style={{ marginBottom: 12 }} />
      )}

      {data?.sufficient && option && (
        <>
          <ReactECharts option={option} notMerge showLoading={loading} style={{ height: 280 }} />
          <details style={{ marginTop: 12 }}>
            <summary style={{ cursor: 'pointer', fontSize: 12 }}>快照来源（{data.points.length}）</summary>
            <div style={{ overflowX: 'auto', marginTop: 8 }}>
              <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 12 }}>
                <thead>
                  <tr>
                    <th align="left">采集时间</th>
                    <th align="left">采集价</th>
                    <th align="left">来源</th>
                  </tr>
                </thead>
                <tbody>
                  {data.points.map((point) => (
                    <tr key={point.id ?? `${point.ts}-${point.price}`}>
                      <td style={{ padding: '4px 0' }}>{formatDateTime(point.ts)}</td>
                      <td>{formatPrice(point.price)}</td>
                      <td>{point.source_label}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        </>
      )}
    </div>
  )
}
