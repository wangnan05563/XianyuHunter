import client from './client'

export type OpportunityStatus = 'pending' | 'observing' | 'needs_review' | 'executed' | 'missed'

export type OpportunitySort = 'score' | 'saving' | 'freshness' | 'confidence' | 'price_asc' | 'first_seen'

export interface OpportunitySortFactors {
  expected_saving: number
  confidence: number
  freshness: number
  rank_score: number
}

export interface OpportunityDecision {
  action: 'observing' | 'approved' | 'ignored' | 'dry_run' | string
  label: string
  note: string | null
  at: string | null
}

export interface OpportunityItem {
  item_id: string
  title: string
  price: number
  thumb_url?: string | null
  region?: string | null
  want_cnt: number
  view_cnt: number
  first_seen: string | null
  last_seen: string | null
  age_days: number
  task_id: string | null
  task_name: string
  target_price: number | null
  estimated_saving: number
  score: number
  risk_level: string | null
  status: OpportunityStatus
  status_label: string
  status_reason: string
  override_status?: string | null
  override_note?: string | null
  decision?: OpportunityDecision | null
  sort_factors: OpportunitySortFactors
}

export type OpportunityBatchAction = 'observe' | 'ignore' | 'dry_run' | 'approve'

export interface OpportunityBatchCheck {
  key: string
  label: string
  status: 'pass' | 'fail' | 'warn'
  detail: string
  blocking: boolean
  fix?: { label: string; route: string | null } | null
}

export interface OpportunityPrecheck {
  item_id: string
  action: 'approve' | 'dry_run'
  passed: boolean
  checklist: OpportunityBatchCheck[]
  warnings: OpportunityBatchCheck[]
  generated_at: string | null
}

export interface OpportunityBatchItem {
  item_id: string
  title: string
  status_before: OpportunityStatus | null
  status_label_before: string | null
  decision: OpportunityDecision | null
  checks: OpportunityBatchCheck[]
  passed: boolean
  warnings: OpportunityBatchCheck[]
  status_after?: OpportunityStatus
  status_label_after?: string
  decision_after?: OpportunityDecision
}

export interface OpportunityBatchResult {
  batch_id: string
  action: OpportunityBatchAction
  action_label: string
  status: 'confirmation_required' | 'rejected' | 'applied'
  requires_confirmation: boolean
  requested: number
  succeeded: number
  failed: number
  applied_count: number
  note: string | null
  request_id: string | null
  items: OpportunityBatchItem[]
  audit: {
    table: string
    batch_id: string
    entries: number
    status: string
  }
  message: string
  generated_at: string
}

export interface OpportunityView {
  id: string
  name: string
  filters: {
    status?: OpportunityStatus | null
    task_id?: string | null
    q?: string | null
    sort?: OpportunitySort
    order?: 'asc' | 'desc'
  }
  updated_at: string
}

export interface OpportunityPricePoint {
  at: string | null
  price: number | null
  source: string
}

export interface OpportunityPriceTrend {
  window_days: number
  sample_size: number
  as_of: string
  points: OpportunityPricePoint[]
  min_price: number | null
  max_price: number | null
  avg_price: number | null
  latest_price: number | null
  change_pct: number | null
  note: string
}

export interface OpportunityBenchmark {
  sample_size: number
  window_days: number
  as_of: string
  median_price: number | null
  low_price: number | null
  high_price: number | null
  p25_price: number | null
  p75_price: number | null
  delta_pct: number | null
  note: string
}

export interface OpportunitySeller {
  id: string
  nick?: string | null
  credit_score?: number | null
  register_days?: number
  on_sale_count?: number
  sold_count?: number
  post_count_30d?: number
  bad_review_count?: number
  in_blacklist?: number
  last_visited?: string | null
}

export interface OpportunityDimension {
  key: 'professional' | 'credit' | 'dispute' | 'price'
  label: string
  score: number | null
  weight: number
  available: boolean
  factors: string[]
}

export interface OpportunityRisk {
  level: string
  label: string
  reasons: string[]
  suggested_action: string
}

export interface OpportunityTrailEvent {
  at: string | null
  type: string
  title: string
  detail: string
}

export interface OpportunityPeer {
  item_id: string
  title: string
  price: number
  score: number
  status: OpportunityStatus
  status_label: string
  thumb_url?: string | null
  price_diff_pct: number | null
}

export interface OpportunityDetail extends OpportunityItem {
  description: string
  seller_id: string | null
  images: string[]
  seller: OpportunitySeller | null
  seller_dimensions: OpportunityDimension[]
  price_trend: OpportunityPriceTrend
  benchmark: OpportunityBenchmark
  risk: OpportunityRisk
  decision_trail: OpportunityTrailEvent[]
  similar: OpportunityPeer[]
  generated_at: string
}

export interface OpportunityQueue {
  items: OpportunityItem[]
  total: number
  limit: number
  offset: number
  counts: Record<OpportunityStatus, number>
  filters: {
    status?: OpportunityStatus | null
    task_id?: string | null
    q?: string | null
    sort: OpportunitySort
    order: 'asc' | 'desc'
  }
  sort: {
    key: OpportunitySort
    label: string
    order: 'asc' | 'desc'
    formula: string
    explain: string
  }
  views: OpportunityView[]
  generated_at: string
}

export interface OpportunityQueueParams {
  status?: OpportunityStatus | ''
  task_id?: string
  q?: string
  sort?: OpportunitySort
  order?: 'asc' | 'desc'
  view_id?: string
  limit?: number
  offset?: number
}

// FR-29（T06879）决策解释与反事实：结论全部来自后端，前端不做任何自算
export interface ExplainFactor {
  dimension: string
  label: string
  score: number | null
  weight: number
  contribution: number | null
  reasons: string[]
}

export interface OpportunityExplanation {
  verdict: 'recommended' | 'not_recommended' | string
  headline: string
  score: number
  risk_level: string
  data_quality: string | null
  factors: ExplainFactor[]
  why: string[]
  reject_reasons: string[]
  price_context: string | null
  traceable: boolean
}

export interface OpportunityExplainResponse {
  item_id: string
  explanation: OpportunityExplanation
  counterfactual_guide: {
    supported_fields: string[]
    usage: string
    disclaimer: string
  }
}

export interface CounterfactualSnapshot {
  score: number
  risk_level: string
  is_passed: boolean
  should_auto_buy: boolean
}

export interface CounterfactualResult {
  item_id: string
  accepted: boolean
  error?: string
  supported_fields?: string[]
  applied?: Array<{ field: string; label: string; from: number | null; to: number }>
  before?: CounterfactualSnapshot
  after?: CounterfactualSnapshot
  score_delta?: number
  verdict_change?: boolean
  changed_dimensions?: Record<string, { label: string; before: number | null; after: number | null }>
  data_drift_note?: string | null
  disclaimer?: string
}

export const opportunityApi = {
  list: (params?: OpportunityQueueParams) =>
    client.get<OpportunityQueue>('/api/opportunities', {
      params: {
        ...params,
        status: params?.status || undefined,
        task_id: params?.task_id || undefined,
        q: params?.q || undefined,
      },
    }).then((r) => r.data),

  updateStatus: (itemId: string, status: 'pending' | 'observing', note?: string) =>
    client.patch<{ item_id: string; status: OpportunityStatus; status_label: string }>(
      `/api/opportunities/${encodeURIComponent(itemId)}/status`,
      { status, note },
    ).then((r) => r.data),

  detail: (itemId: string) =>
    client.get<OpportunityDetail>(`/api/opportunities/${encodeURIComponent(itemId)}/detail`)
      .then((r) => r.data),

  precheck: (itemId: string, action: 'approve' | 'dry_run' = 'approve') =>
    client.get<OpportunityPrecheck>(
      `/api/opportunities/${encodeURIComponent(itemId)}/precheck`,
      { params: { action } },
    ).then((r) => r.data),

  batch: (
    action: OpportunityBatchAction,
    itemIds: string[],
    options?: { confirm?: boolean; note?: string },
  ) =>
    client.post<OpportunityBatchResult>('/api/opportunities/batch', {
      action,
      item_ids: itemIds,
      confirm: options?.confirm ?? false,
      note: options?.note,
    }).then((r) => r.data),

  listViews: () =>
    client.get<{ views: OpportunityView[] }>('/api/opportunities/views').then((r) => r.data.views),

  saveView: (name: string, filters: OpportunityView['filters']) =>
    client.post<OpportunityView>('/api/opportunities/views', { name, filters }).then((r) => r.data),

  deleteView: (viewId: string) =>
    client.delete<{ deleted: boolean; id: string }>(
      `/api/opportunities/views/${encodeURIComponent(viewId)}`,
    ).then((r) => r.data),

  explain: (itemId: string) =>
    client.get<OpportunityExplainResponse>(
      `/api/opportunities/${encodeURIComponent(itemId)}/explain`,
    ).then((r) => r.data),

  counterfactual: (
    itemId: string,
    whatIf: { price?: number; seller_on_sale_count?: number },
  ) =>
    client.post<CounterfactualResult>(
      `/api/opportunities/${encodeURIComponent(itemId)}/counterfactual`,
      whatIf,
    ).then((r) => r.data),
}
