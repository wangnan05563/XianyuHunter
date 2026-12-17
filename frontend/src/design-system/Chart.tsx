import { useId } from 'react'

export interface DsChartProps {
  /** 按时间从旧到新排列；少于 2 个样本不画曲线。 */
  readonly values: readonly number[]
  /** 图表摘要，供读屏朗读；例如「近 7 天采集价，最低 3899 元」。 */
  readonly ariaLabel: string
  readonly height?: number
  readonly emptyText?: string
  readonly className?: string
}

const VIEW_WIDTH = 640
const PADDING_X = 18
const PADDING_Y = 16

function buildPoints(values: readonly number[], height: number) {
  const min = Math.min(...values)
  const max = Math.max(...values)
  const span = max - min || 1
  const usableWidth = VIEW_WIDTH - PADDING_X * 2
  const usableHeight = height - PADDING_Y * 2

  return values.map((value, index) => ({
    x: PADDING_X + (usableWidth * index) / Math.max(values.length - 1, 1),
    y: height - PADDING_Y - ((value - min) / span) * usableHeight,
  }))
}

function formatPoint(point: { x: number; y: number }): string {
  return `${point.x.toFixed(1)} ${point.y.toFixed(1)}`
}

/** 走线图：只画已有样本，样本不足时显式降级，不生成假曲线。 */
export default function DsChart({
  values,
  ariaLabel,
  height = 140,
  emptyText = '样本不足，暂不绘制曲线',
  className,
}: DsChartProps) {
  const titleId = useId()
  const samples = values.filter((value) => Number.isFinite(value))

  if (samples.length < 2) {
    return (
      <div className={['ds-chart__empty', className].filter(Boolean).join(' ')} role="img" aria-label={ariaLabel}>{/* NOSONAR - 走线图由内联 SVG 绘制，role=img 供读屏整体朗读 */}
        {emptyText}
      </div>
    )
  }

  const points = buildPoints(samples, height)
  const linePath = `M ${points.map(formatPoint).join(' L ')}`
  const baseline = height - PADDING_Y
  const areaPath = `${linePath} L ${points[points.length - 1].x.toFixed(1)} ${baseline} L ${points[0].x.toFixed(1)} ${baseline} Z`
  const gridLines = [0.25, 0.5, 0.75]

  return (
    <div className={['ds-chart', className].filter(Boolean).join(' ')} role="img" aria-labelledby={titleId}>{/* NOSONAR - 走线图由内联 SVG 绘制，role=img 供读屏整体朗读 */}
      <span className="ds-sr-only" id={titleId}>
        {ariaLabel}
      </span>
      <svg
        viewBox={`0 0 ${VIEW_WIDTH} ${height}`}
        preserveAspectRatio="none"
        focusable="false"
        aria-hidden="true"
      >
        {gridLines.map((ratio) => (
          <line
            key={ratio}
            className="ds-chart__grid"
            x1={PADDING_X}
            x2={VIEW_WIDTH - PADDING_X}
            y1={PADDING_Y + (height - PADDING_Y * 2) * ratio}
            y2={PADDING_Y + (height - PADDING_Y * 2) * ratio}
          />
        ))}
        <path className="ds-chart__area" d={areaPath} />
        <path className="ds-chart__line" d={linePath} />
        {points.map((point, index) => (
          <circle
            key={`${point.x}-${point.y}-${index}`}
            className="ds-chart__point"
            cx={point.x}
            cy={point.y}
            r={index === points.length - 1 ? 4 : 2.5}
          />
        ))}
      </svg>
    </div>
  )
}
