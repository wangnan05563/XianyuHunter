import client from './client'

export type OpportunityStatus = 'pending' | 'observing' | 'needs_review' | 'executed' | 'missed'

export type OpportunitySort = 'score' | 'saving' | 'freshness' | 'confidence' | 'price_asc' | 'first_seen'

export interface OpportunitySortFactors {
  expected_saving: number
  confidence: number
  freshness: number
  rank_score: number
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
  override_note?: string | null
  sort_factors: OpportunitySortFactors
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

  listViews: () =>
    client.get<{ views: OpportunityView[] }>('/api/opportunities/views').then((r) => r.data.views),

  saveView: (name: string, filters: OpportunityView['filters']) =>
    client.post<OpportunityView>('/api/opportunities/views', { name, filters }).then((r) => r.data),

  deleteView: (viewId: string) =>
    client.delete<{ deleted: boolean; id: string }>(
      `/api/opportunities/views/${encodeURIComponent(viewId)}`,
    ).then((r) => r.data),
}
