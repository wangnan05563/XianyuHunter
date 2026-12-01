import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { App as AntdApp } from 'antd'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { opportunityApi } from '../../../api/opportunity'
import DecisionExplainPanel from '../DecisionExplainPanel'

vi.mock('../../../api/opportunity', () => ({
  opportunityApi: {
    explain: vi.fn(),
    counterfactual: vi.fn(),
  },
}))

const EXPLAIN = {
  item_id: 'i1',
  explanation: {
    verdict: 'not_recommended',
    headline: '综合评分 55（high），未达推荐线',
    score: 55,
    risk_level: 'high',
    data_quality: null,
    factors: [
      {
        dimension: 'price', label: '价格', score: 40, weight: 30, contribution: 12,
        reasons: ['[价格] 接近任务最高可接受价，利润空间有限'],
      },
      {
        dimension: 'credit', label: '信用', score: null, weight: 25, contribution: null, reasons: [],
      },
    ],
    why: ['价格维度得分仅 40（权重 30），是主要拖累项'],
    reject_reasons: [],
    price_context: '当前价 9000 相对任务最高可接受价 9500 低 500.00 元',
    traceable: true,
  },
  counterfactual_guide: {
    supported_fields: ['price', 'seller_on_sale_count'],
    usage: 'POST /api/opportunities/i1/counterfactual {"price": 8000}',
    disclaimer: '反事实为基于现有评分因子的确定性重算，不构成成交、降价或平台排序结果的承诺。',
  },
}

const CF_ACCEPTED = {
  item_id: 'i1',
  accepted: true,
  applied: [{ field: 'price', label: '商品价格', from: 9000, to: 8000 }],
  before: { score: 55, risk_level: 'high', is_passed: false, should_auto_buy: false },
  after: { score: 63, risk_level: 'medium', is_passed: true, should_auto_buy: false },
  score_delta: 8,
  verdict_change: true,
  changed_dimensions: { price: { label: '价格', before: 40, after: 60 } },
  data_drift_note: null,
  disclaimer: EXPLAIN.counterfactual_guide.disclaimer,
}

function renderPanel() {
  return render(
    <AntdApp>
      <DecisionExplainPanel itemId="i1" />
    </AntdApp>,
  )
}

beforeEach(() => {
  vi.mocked(opportunityApi.explain).mockReset()
  vi.mocked(opportunityApi.counterfactual).mockReset()
  vi.mocked(opportunityApi.explain).mockResolvedValue(EXPLAIN as never)
})

describe('DecisionExplainPanel（T06879）', () => {
  it('渲染后端结论头部与因子卡，因子可展开追溯到 reasons', async () => {
    renderPanel()
    await waitFor(() => expect(screen.getByText(EXPLAIN.explanation.headline)).toBeInTheDocument())
    expect(screen.getByText('为什么不推荐')).toBeInTheDocument()
    expect(screen.getByText('价格维度得分仅 40（权重 30），是主要拖累项')).toBeInTheDocument()
    expect(screen.getByText('当前价 9000 相对任务最高可接受价 9500 低 500.00 元')).toBeInTheDocument()

    const priceSummary = screen.getByText('价格').closest('details') as HTMLDetailsElement
    expect(priceSummary.open).toBe(false)
    await userEvent.click(priceSummary.querySelector('summary') as HTMLElement)
    expect(screen.getByText('[价格] 接近任务最高可接受价，利润空间有限')).toBeInTheDocument()
    // 无 reasons 的维度给出明确占位而非空列表
    const creditSummary = screen.getByText('信用').closest('details') as HTMLDetailsElement
    await userEvent.click(creditSummary.querySelector('summary') as HTMLElement)
    expect(screen.getByText('该维度无独立归因记录')).toBeInTheDocument()
  })

  it('explain 失败时降级为警告卡，不影响抽屉其余内容', async () => {
    vi.mocked(opportunityApi.explain).mockRejectedValue(new Error('评估记录缺失'))
    renderPanel()
    await waitFor(() => expect(screen.getByText('决策解释暂不可用')).toBeInTheDocument())
    expect(screen.getByText('评估记录缺失')).toBeInTheDocument()
  })

  it('未填任何假设时禁用重算按钮；填价格后按白名单字段调用并渲染 before→after 与免责声明', async () => {
    vi.mocked(opportunityApi.counterfactual).mockResolvedValue(CF_ACCEPTED as never)
    renderPanel()
    await waitFor(() => expect(screen.getByText(EXPLAIN.explanation.headline)).toBeInTheDocument())

    const submit = screen.getByRole('button', { name: /重算评分/ })
    expect(submit).toBeDisabled()

    await userEvent.type(screen.getByLabelText('反事实商品价格'), '8000')
    await waitFor(() => expect(submit).not.toBeDisabled())
    await userEvent.click(submit)

    await waitFor(() => expect(opportunityApi.counterfactual).toHaveBeenCalledWith('i1', { price: 8000 }))
    expect(screen.getByText('商品价格：9000 → 8000')).toBeInTheDocument()
    expect(screen.getByText(/重算前 55 分 · high · 未过线/)).toBeInTheDocument()
    expect(screen.getByText(/重算后 63 分 · medium · 过线/)).toBeInTheDocument()
    expect(screen.getByText('（+8 分）')).toBeInTheDocument()
    expect(screen.getByText(/· 推荐结论发生变化/)).toBeInTheDocument()
    expect(screen.getByText('价格：40 → 60')).toBeInTheDocument()
    expect(screen.getByText(EXPLAIN.counterfactual_guide.disclaimer)).toBeInTheDocument()
  })

  it('后端拒绝假设时展示错误与可问范围，不渲染评分对比', async () => {
    vi.mocked(opportunityApi.counterfactual).mockResolvedValue({
      item_id: 'i1', accepted: false, error: 'price 必须为正数',
      supported_fields: ['price', 'seller_on_sale_count'],
    } as never)
    renderPanel()
    await waitFor(() => expect(screen.getByText(EXPLAIN.explanation.headline)).toBeInTheDocument())
    await userEvent.type(screen.getByLabelText('反事实卖家在售数'), '5')
    await userEvent.click(screen.getByRole('button', { name: /重算评分/ }))
    await waitFor(() => expect(screen.getByText('该假设不被支持')).toBeInTheDocument())
    expect(screen.getByText(/price 必须为正数/)).toBeInTheDocument()
    expect(screen.getByText(/可问范围：商品价格、卖家在售数/)).toBeInTheDocument()
    expect(screen.queryByText(/重算前/)).not.toBeInTheDocument()
  })

  it('数据漂移提示独立呈现', async () => {
    vi.mocked(opportunityApi.counterfactual).mockResolvedValue({
      ...CF_ACCEPTED,
      data_drift_note: '注意：以当前数据重算的基线分为 58，与评估时保存的 55 不一致。',
    } as never)
    renderPanel()
    await waitFor(() => expect(screen.getByText(EXPLAIN.explanation.headline)).toBeInTheDocument())
    await userEvent.type(screen.getByLabelText('反事实商品价格'), '7000')
    await userEvent.click(screen.getByRole('button', { name: /重算评分/ }))
    await waitFor(() => expect(screen.getByText('数据漂移提示')).toBeInTheDocument())
    expect(screen.getByText('注意：以当前数据重算的基线分为 58，与评估时保存的 55 不一致。')).toBeInTheDocument()
  })

  it('what-if 入口只开放后端 supported_fields，文案不承诺成交或排序结果', async () => {
    renderPanel()
    await waitFor(() => expect(screen.getByText(EXPLAIN.explanation.headline)).toBeInTheDocument())
    expect(screen.getByText(/仅支持调整：商品价格、卖家在售数/)).toBeInTheDocument()
    expect(screen.getAllByRole('spinbutton').length).toBe(2)
    const container = screen.getByLabelText('反事实商品价格')
      .closest('section') as HTMLElement
    expect(container.textContent).not.toMatch(/一定会成交|必降|排名提升/)
  })
})
