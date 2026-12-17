import { useEffect, useState, type ReactNode } from 'react'
import { Drawer, Spin, Tag } from 'antd'
import {
  opportunityApi,
  type OpportunityDetail,
  type OpportunityDimension,
  type OpportunityStatus,
} from '../../api/opportunity'
import { DsButton, DsChart, DsEmptyState, DsStatus } from '../../design-system'
import RehearsalPanel from '../../components/rehearsal/RehearsalPanel'
import DecisionExplainPanel from './DecisionExplainPanel'
import { formatShortDateTime } from '../../utils/timeFormat'

const STATUS_TONE: Record<OpportunityStatus, 'neutral' | 'success' | 'warning' | 'danger' | 'info'> = {
  pending: 'warning',
  observing: 'info',
  needs_review: 'danger',
  executed: 'success',
  missed: 'neutral',
}

function decisionTone(action: string | undefined): 'neutral' | 'info' | 'warning' {
  if (action === 'approved') return 'info'
  if (action === 'dry_run') return 'warning'
  return 'neutral'
}

const RISK_COLORS: Record<string, string | undefined> = {
  low: 'green',
  medium: 'orange',
  high: 'red',
  extreme: 'red',
}

function money(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `¥${value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function pct(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `${value > 0 ? '+' : ''}${value.toFixed(1)}%`
}

function time(value: string | null | undefined): string {
  if (!value) return '—'
  return formatShortDateTime(value, 'month-day-time')
}

function DimensionBlock({ dimension }: { readonly dimension: OpportunityDimension }) {
  return (
    <details className="opp-detail-dim">
      <summary>
        <span className="opp-detail-dim__label">{dimension.label}</span>
        <strong>{dimension.score === null ? '数据不足' : `${dimension.score} 分`}</strong>
        <span className="opp-detail-dim__weight">权重 {dimension.weight}%</span>
      </summary>
      <ul className="opp-detail-dim__factors">
        {dimension.factors.map((factor) => <li key={factor}>{factor}</li>)}
        {!dimension.available && <li>该维度缺少采集数据，已按剩余维度归一化</li>}
      </ul>
    </details>
  )
}

interface OpportunityDetailDrawerProps {
  readonly itemId: string | null
  readonly open: boolean
  readonly onClose: () => void
  readonly onSelectItem?: (itemId: string) => void
}

export default function OpportunityDetailDrawer({ // NOSONAR - 抽屉同时承载详情多区块展示与加载/错误状态编排，拆分需跨多组领域数据字段，暂保持单组件
  itemId,
  open,
  onClose,
  onSelectItem,
}: OpportunityDetailDrawerProps) {
  const [detail, setDetail] = useState<OpportunityDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [reloadKey, setReloadKey] = useState(0)

  useEffect(() => {
    if (!open || !itemId) return
    let active = true
    setLoading(true)
    setError(null)
    setDetail(null)
    opportunityApi.detail(itemId)
      .then((res) => { if (active) setDetail(res) })
      .catch((e) => { if (active) setError(e instanceof Error ? e.message : '机会详情加载失败') })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [itemId, open, reloadKey])

  const title = (
    <div className="opp-detail-title">
      <span>机会详情</span>
      <span className="opp-detail-title__sub">价格证据 · 卖家评分 · 风险与决策轨迹</span>
    </div>
  )

  let body: ReactNode
  if (loading) {
    body = (
        <div className="opp-detail-loading"><Spin /></div>
    )
  } else if (error) {
    body = (
        <DsEmptyState
          variant="error"
          title="详情加载失败"
          description={error}
          action={<DsButton onClick={() => setReloadKey((value) => value + 1)}>重试</DsButton>}
        />
    )
  } else if (detail === null) {
    body = (
        <DsEmptyState variant="empty" title="暂无可展示的机会详情" description="请从机会队列中重新打开。" />
    )
  } else {
    body = (
        <div className="opp-detail">
          <header className="opp-detail-hero">
            <div className="opp-detail-hero__main">
              <h3>{detail.title}</h3>
              <p>{detail.task_name}{detail.region ? ` · ${detail.region}` : ''}</p>
            </div>
            <div className="opp-detail-hero__status">
              <DsStatus tone={STATUS_TONE[detail.status]}>{detail.status_label}</DsStatus>
              {detail.decision && (
                <DsStatus tone={decisionTone(detail.decision.action)}>{detail.decision.label}</DsStatus>
              )}
            </div>
          </header>

          <RehearsalPanel itemId={detail.item_id} />

          {/* FR-29（T06879）：决策解释因子卡 + what-if 反事实，结论均来自后端 */}
          <DecisionExplainPanel itemId={detail.item_id} />

          <dl className="opp-detail-metrics">
            <div><dt>当前价</dt><dd>{money(detail.price)}</dd></div>
            <div><dt>目标价</dt><dd>{money(detail.target_price)}</dd></div>
            <div><dt>预计可省</dt><dd className="opp-detail-saving">{money(detail.estimated_saving)}</dd></div>
            <div><dt>可信度</dt><dd>{detail.score} 分</dd></div>
          </dl>
          <p className="opp-detail-reason">{detail.status_reason}</p>
          <p className="opp-detail-note">
            当前价样本 1 · 采集时间 {time(detail.last_seen)} · 来源：商品最近一次采集
          </p>

          <section className="opp-detail-section" aria-labelledby="opp-price-title">
            <div className="opp-detail-section__head">
              <h4 id="opp-price-title">价格走势</h4>
              <span>
                近 {detail.price_trend.window_days} 天 · {detail.price_trend.sample_size} 个快照 · 截止 {time(detail.price_trend.as_of)}
              </span>
            </div>
            <DsChart
              values={detail.price_trend.points.map((point) => point.price).filter((price): price is number => price !== null)}
              ariaLabel={`${detail.title} 近 ${detail.price_trend.window_days} 天价格走势，样本 ${detail.price_trend.sample_size} 个，最低 ${money(detail.price_trend.min_price)}`}
              height={130}
            />
            <dl className="opp-detail-grid">
              <div><dt>最低</dt><dd>{money(detail.price_trend.min_price)}</dd></div>
              <div><dt>最高</dt><dd>{money(detail.price_trend.max_price)}</dd></div>
              <div><dt>均价</dt><dd>{money(detail.price_trend.avg_price)}</dd></div>
              <div><dt>区间变化</dt><dd>{pct(detail.price_trend.change_pct)}</dd></div>
            </dl>
            <p className="opp-detail-note">{detail.price_trend.note}</p>
            <ul className="opp-detail-samples">
              {detail.price_trend.points.slice(-4).map((point, index) => (
                <li key={`${point.at}-${index}`}>
                  <span>{time(point.at)}</span>
                  <strong>{money(point.price)}</strong>
                  <span>样本 {index + 1} · {point.source}</span>
                </li>
              ))}
            </ul>
          </section>

          <section className="opp-detail-section" aria-labelledby="opp-benchmark-title">
            <div className="opp-detail-section__head">
              <h4 id="opp-benchmark-title">同款基准</h4>
              <span>
                近 {detail.benchmark.window_days} 天 · {detail.benchmark.sample_size} 个在售样本 · 截止 {time(detail.benchmark.as_of)}
              </span>
            </div>
            <dl className="opp-detail-grid">
              <div><dt>中位价</dt><dd>{money(detail.benchmark.median_price)}</dd></div>
              <div><dt>P25 / P75</dt><dd>{money(detail.benchmark.p25_price)} / {money(detail.benchmark.p75_price)}</dd></div>
              <div><dt>区间</dt><dd>{money(detail.benchmark.low_price)} – {money(detail.benchmark.high_price)}</dd></div>
              <div><dt>相对中位</dt><dd>{pct(detail.benchmark.delta_pct)}</dd></div>
            </dl>
            <p className="opp-detail-note">{detail.benchmark.note}</p>
            {detail.benchmark.sample_size < 3 && (
              <output className="opp-detail-warning">样本不足 3 条，基准仅供参考，不建议据此单独出手。</output>
            )}
          </section>

          <section className="opp-detail-section" aria-labelledby="opp-seller-title">
            <div className="opp-detail-section__head">
              <h4 id="opp-seller-title">卖家四维评分</h4>
              <span>
                {detail.seller?.nick || detail.seller_id || '卖家未知'}
                {detail.seller?.credit_score !== null && detail.seller?.credit_score !== undefined
                  ? ` · 信用 ${detail.seller.credit_score}`
                  : ''}
              </span>
            </div>
            <div className="opp-detail-dims">
              {detail.seller_dimensions.map((dimension) => (
                <DimensionBlock key={dimension.key} dimension={dimension} />
              ))}
            </div>
            <p className="opp-detail-hint">展开每个维度可查看具体因子；缺失维度按剩余维度归一化。</p>
          </section>

          <section className={`opp-detail-risk opp-detail-risk--${detail.risk.level}`} aria-labelledby="opp-risk-title">
            <div className="opp-detail-risk__head">
              <h4 id="opp-risk-title">风险与建议动作</h4>
              <Tag color={RISK_COLORS[detail.risk.level]}>
                {detail.risk.label}
              </Tag>
            </div>
            <p className="opp-detail-risk__action"><strong>建议动作：</strong>{detail.risk.suggested_action}</p>
            {detail.risk.reasons.length > 0 && (
              <ul className="opp-detail-risk__reasons">
                {detail.risk.reasons.map((reason) => <li key={reason}>{reason}</li>)}
              </ul>
            )}
          </section>

          <section className="opp-detail-section" aria-labelledby="opp-trail-title">
            <div className="opp-detail-section__head">
              <h4 id="opp-trail-title">决策轨迹</h4>
              <span>{detail.decision_trail.length} 条记录</span>
            </div>
            <ol className="opp-detail-trail">
              {detail.decision_trail.map((event, index) => (
                <li key={`${event.type}-${event.at}-${index}`}>
                  <span className="opp-detail-trail__at">{time(event.at)}</span>
                  <div>
                    <strong>{event.title}</strong>
                    <p>{event.detail}</p>
                  </div>
                </li>
              ))}
            </ol>
          </section>

          <section className="opp-detail-section" aria-labelledby="opp-similar-title">
            <div className="opp-detail-section__head">
              <h4 id="opp-similar-title">类似商品</h4>
              <span>同任务 · 按价差从近到远</span>
            </div>
            {detail.similar.length === 0 ? (
              <DsEmptyState variant="empty" title="暂无同任务样本" description="同任务下还没有其他通过评估的商品。" />
            ) : (
              <ul className="opp-detail-peers">
                {detail.similar.map((peer) => (
                  <li key={peer.item_id}>
                    <div className="opp-detail-peer__main">
                      <strong>{peer.title}</strong>
                      <span>{peer.status_label} · {peer.score} 分</span>
                    </div>
                    <div className="opp-detail-peer__price">
                      <strong>{money(peer.price)}</strong>
                      <span>{pct(peer.price_diff_pct)}</span>
                    </div>
                    {onSelectItem && (
                      <DsButton size="small" onClick={() => onSelectItem(peer.item_id)}>查看</DsButton>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          {detail.description && (
            <section className="opp-detail-section" aria-labelledby="opp-desc-title">
              <div className="opp-detail-section__head">
                <h4 id="opp-desc-title">商品描述</h4>
              </div>
              <p className="opp-detail-description">{detail.description}</p>
            </section>
          )}
        </div>
    )
  }

  return (
    <Drawer
      title={title}
      open={open}
      onClose={onClose}
      width="min(640px, 100vw)"
      rootClassName="opp-detail-drawer"
      destroyOnHidden
    >
      {body}
    </Drawer>
  )
}
