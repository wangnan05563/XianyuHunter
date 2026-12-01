import { useEffect, useState } from 'react'
import { Alert, InputNumber, Spin } from 'antd'
import {
  opportunityApi,
  type CounterfactualResult,
  type OpportunityExplainResponse,
} from '../../api/opportunity'
import { DsButton } from '../../design-system'

const FIELD_LABELS: Record<string, string> = {
  price: '商品价格',
  seller_on_sale_count: '卖家在售数',
}

function fmtNum(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return Number.isInteger(value) ? String(value) : value.toFixed(2)
}

function snapshotLine(label: string, snap: CounterfactualResult['before']) {
  if (!snap) return null
  return (
    <span className="opp-explain-cf__snap">
      {label} {snap.score} 分 · {snap.risk_level}
      {snap.is_passed ? ' · 过线' : ' · 未过线'}
    </span>
  )
}

interface DecisionExplainPanelProps {
  readonly itemId: string
}

export default function DecisionExplainPanel({ itemId }: DecisionExplainPanelProps) {
  const [data, setData] = useState<OpportunityExplainResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [price, setPrice] = useState<number | null>(null)
  const [onSale, setOnSale] = useState<number | null>(null)
  const [cfResult, setCfResult] = useState<CounterfactualResult | null>(null)
  const [cfBusy, setCfBusy] = useState(false)
  const [cfError, setCfError] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError(null)
    setData(null)
    setCfResult(null)
    opportunityApi.explain(itemId)
      .then((res) => { if (active) setData(res) })
      .catch((e) => { if (active) setError(e instanceof Error ? e.message : '决策解释加载失败') })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [itemId])

  const canSubmit = (price !== null && price > 0) || (onSale !== null && onSale >= 0)

  async function submitCounterfactual() {
    if (!canSubmit) return
    setCfBusy(true)
    setCfError(null)
    try {
      const whatIf: { price?: number; seller_on_sale_count?: number } = {}
      if (price !== null && price > 0) whatIf.price = price
      if (onSale !== null && onSale >= 0) whatIf.seller_on_sale_count = onSale
      setCfResult(await opportunityApi.counterfactual(itemId, whatIf))
    } catch (e) {
      setCfError(e instanceof Error ? e.message : '反事实推导请求失败')
      setCfResult(null)
    } finally {
      setCfBusy(false)
    }
  }

  if (loading) {
    return (
      <section className="opp-detail-section" aria-labelledby="opp-explain-title">
        <div className="opp-detail-section__head"><h4 id="opp-explain-title">决策解释</h4></div>
        <div className="opp-detail-loading"><Spin size="small" /></div>
      </section>
    )
  }
  if (error || !data) {
    return (
      <section className="opp-detail-section" aria-labelledby="opp-explain-title">
        <div className="opp-detail-section__head"><h4 id="opp-explain-title">决策解释</h4></div>
        <Alert type="warning" showIcon message="决策解释暂不可用" description={error ?? '后端未返回解释数据。'} />
      </section>
    )
  }

  const { explanation, counterfactual_guide: guide } = data

  return (
    <section className="opp-detail-section" aria-labelledby="opp-explain-title">
      <div className="opp-detail-section__head">
        <h4 id="opp-explain-title">决策解释</h4>
        <span>
          <span className={`opp-explain-verdict opp-explain-verdict--${explanation.verdict}`}>
            {explanation.verdict === 'recommended' ? '为什么推荐' : '为什么不推荐'}
          </span>
        </span>
      </div>
      <p className="opp-detail-reason">{explanation.headline}</p>
      {explanation.why.length > 0 && (
        <ul className="opp-detail-risk__reasons">
          {explanation.why.map((line, index) => <li key={`${line}-${index}`}>{line}</li>)}
        </ul>
      )}
      {explanation.price_context && (
        <p className="opp-detail-note">{explanation.price_context}</p>
      )}
      <div className="opp-detail-dims">
        {explanation.factors.map((factor) => (
          <details key={factor.dimension} className="opp-detail-dim">
            <summary>
              <span className="opp-detail-dim__label">{factor.label}</span>
              <strong>{factor.score === null ? '数据不足' : `${factor.score} 分`}</strong>
              <span className="opp-detail-dim__weight">
                权重 {factor.weight}% · 加权贡献 {factor.contribution === null ? '—' : factor.contribution}
              </span>
            </summary>
            <ul className="opp-detail-dim__factors">
              {factor.reasons.map((reason) => <li key={reason}>{reason}</li>)}
              {factor.reasons.length === 0 && <li>该维度无独立归因记录</li>}
            </ul>
          </details>
        ))}
      </div>
      <p className="opp-detail-hint">展开每个因子可查看评估时保存的归因句子，结论与评分同源。</p>

      <div className="opp-explain-cf">
        <h5>What-if 反事实推导</h5>
        <p className="opp-detail-note">
          仅支持调整：{guide.supported_fields.map((f) => FIELD_LABELS[f] ?? f).join('、')}。
          其他因素不开放假设入口。
        </p>
        <div className="opp-explain-cf__form">
          <label>
            商品价格
            <InputNumber
              min={0.01}
              placeholder="假想价格"
              value={price}
              onChange={(v) => setPrice(typeof v === 'number' ? v : null)}
              aria-label="反事实商品价格"
            />
          </label>
          <label>
            卖家在售数
            <InputNumber
              min={0}
              precision={0}
              placeholder="假想在售数"
              value={onSale}
              onChange={(v) => setOnSale(typeof v === 'number' ? v : null)}
              aria-label="反事实卖家在售数"
            />
          </label>
          <DsButton type="primary" disabled={!canSubmit} loading={cfBusy} onClick={submitCounterfactual}>
            重算评分
          </DsButton>
        </div>
        {cfError && (
          <Alert type="error" showIcon message="反事实推导失败" description={cfError} />
        )}
        {cfResult && !cfResult.accepted && (
          <Alert
            type="warning"
            showIcon
            message="该假设不被支持"
            description={`${cfResult.error ?? '未接受重算'}；可问范围：${(cfResult.supported_fields ?? guide.supported_fields).map((f) => FIELD_LABELS[f] ?? f).join('、')}`}
          />
        )}
        {cfResult && cfResult.accepted && (
          <div className="opp-explain-cf__result">
            {(cfResult.applied ?? []).map((a) => (
              <p key={a.field} className="opp-detail-note">
                {a.label}：{fmtNum(a.from)} → {fmtNum(a.to)}
              </p>
            ))}
            <p className="opp-explain-cf__delta">
              评分变化：{snapshotLine('重算前', cfResult.before)} → {snapshotLine('重算后', cfResult.after)}
              {typeof cfResult.score_delta === 'number' && (
                <strong>（{cfResult.score_delta > 0 ? `+${cfResult.score_delta}` : cfResult.score_delta} 分）</strong>
              )}
              {cfResult.verdict_change && <span> · 推荐结论发生变化</span>}
            </p>
            {Object.keys(cfResult.changed_dimensions ?? {}).length > 0 && (
              <ul className="opp-detail-risk__reasons">
                {Object.entries(cfResult.changed_dimensions ?? {}).map(([key, dim]) => (
                  <li key={key}>
                    {dim.label}：{fmtNum(dim.before)} → {fmtNum(dim.after)}
                  </li>
                ))}
              </ul>
            )}
            {cfResult.data_drift_note && (
              <Alert type="warning" showIcon message="数据漂移提示" description={cfResult.data_drift_note} />
            )}
            <Alert type="info" showIcon message="免责声明" description={cfResult.disclaimer ?? guide.disclaimer} />
          </div>
        )}
      </div>
    </section>
  )
}
