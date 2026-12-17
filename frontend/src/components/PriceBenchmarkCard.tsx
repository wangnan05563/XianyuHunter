import { Alert, Progress, Space, Tag } from 'antd'
import type { PriceBenchmark } from '../api/item'
import { formatDateTime } from '../utils/timeFormat'

function formatPrice(value: number | null): string {
  return typeof value === 'number' ? `¥${value.toFixed(2)}` : '—'
}

function formatPercent(value: number | null): string {
  return typeof value === 'number' ? `${value.toFixed(1)}%` : '—'
}

function tierColor(tier: PriceBenchmark['tier']): string {
  if (tier === 'market') return 'green'
  if (tier === 'reference') return 'orange'
  return 'default'
}

export default function PriceBenchmarkCard({ benchmark }: { readonly benchmark: PriceBenchmark }) {
  const tagColor = tierColor(benchmark.tier)
  const metrics = [
    { label: `${benchmark.label}（中位价）`, value: formatPrice(benchmark.median_price) },
    { label: 'P25 – P75', value: `${formatPrice(benchmark.p25_price)} – ${formatPrice(benchmark.p75_price)}` },
    { label: '有效样本 / 匹配 / 剔除', value: `${benchmark.sample_count} / ${benchmark.matched_count} / ${benchmark.excluded_count}` },
    { label: '当前价所处分位', value: formatPercent(benchmark.current_percentile) },
    { label: '当前价相对中位价', value: formatPercent(benchmark.current_vs_median_pct) },
    { label: '样本更新时间', value: formatDateTime(benchmark.updated_at) },
  ]

  return (
    <section aria-label="市场基准" style={{ border: '1px solid #f0f0f0', borderRadius: 8, padding: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <Space wrap>
          <strong>{benchmark.label}</strong>
          <Tag color="blue">{benchmark.price_type_label}</Tag>
          <Tag color={tagColor}>{benchmark.confidence.summary}</Tag>
        </Space>
        <span style={{ fontSize: 12, color: '#666' }}>回看 {benchmark.window_days} 天</span>
      </div>

      {benchmark.tier !== 'unavailable' && (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 8, margin: '12px 0' }}>
            {metrics.map((metric) => (
              <div key={metric.label} style={{ padding: '8px 10px', background: '#fafafa', borderRadius: 6 }}>
                <div style={{ fontSize: 12, color: '#666' }}>{metric.label}</div>
                <div style={{ fontSize: 15, fontWeight: 600 }}>{metric.value}</div>
              </div>
            ))}
          </div>
          <Progress percent={benchmark.confidence.score} size="small" style={{ marginBottom: 8 }} />
        </>
      )}

      {benchmark.insufficient_reason && (
        <Alert
          type={benchmark.tier === 'reference' ? 'warning' : 'info'}
          showIcon
          message={benchmark.insufficient_reason}
          style={{ marginBottom: 8 }}
        />
      )}

      <div style={{ fontSize: 12, color: '#666', marginBottom: 8 }}>{benchmark.note}</div>

      <details>
        <summary style={{ cursor: 'pointer', fontSize: 12 }}>匹配与异常价剔除说明</summary>
        <div style={{ marginTop: 8, fontSize: 12, color: '#555' }}>
          <p>{benchmark.match_summary.description}</p>
          <p>{benchmark.outlier_rule.explanation}</p>
          {benchmark.outlier_rule.applied && (
            <p>
              有效区间：{formatPrice(benchmark.outlier_rule.lower_bound)} – {formatPrice(benchmark.outlier_rule.upper_bound)}
            </p>
          )}
          <ul style={{ paddingLeft: 18, margin: '8px 0' }}>
            {benchmark.confidence.factors.map((factor) => (
              <li key={factor.label}>
                {factor.label}：{factor.points}/{factor.max_points} 分。{factor.detail}
              </li>
            ))}
          </ul>
          {benchmark.excluded_samples.length > 0 && (
            <div style={{ overflowX: 'auto' }}>
              <table style={{ width: '100%', borderCollapse: 'collapse' }}>
                <thead>
                  <tr>
                    <th align="left">商品</th>
                    <th align="left">采集价</th>
                    <th align="left">剔除原因</th>
                  </tr>
                </thead>
                <tbody>
                  {benchmark.excluded_samples.map((sample) => (
                    <tr key={sample.item_id}>
                      <td style={{ padding: '4px 8px 4px 0' }}>{sample.title}</td>
                      <td>{formatPrice(sample.price)}</td>
                      <td>{sample.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </details>
    </section>
  )
}
