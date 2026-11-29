import client from './client'

/** 行动中心统一收件箱（FR-22）的展示契约，与后端 api/v3/inbox 响应逐字段对齐。 */
export type InboxType = 'approval' | 'price' | 'account' | 'execution' | 'weekly'
export type InboxPriority = 'critical' | 'attention' | 'normal' | 'digest'
export type InboxReadFilter = 'unread' | 'read'

export interface InboxItem {
  id: string
  item_key: string
  type: InboxType
  type_label: string
  priority: InboxPriority
  priority_label: string
  title: string
  body: string
  source: string
  source_label: string
  ref_type: string | null
  ref_id: string | null
  deep_link: string | null
  status: string
  read_at: string | null
  acted_at: string | null
  created_at: string
  unread: boolean
  age_minutes?: number | null
}

export interface InboxGroup {
  priority: InboxPriority
  priority_label: string
  items: InboxItem[]
  total: number
  unread: number
}

export interface InboxTypeCount {
  value: InboxType
  label: string
  count: number
}

export interface InboxPriorityCount {
  value: InboxPriority
  label: string
  count: number
}

export interface InboxSummary {
  pending: number
  processed_today: number
  avg_response_minutes: number | null
  weekly_rate: number
}

export interface InboxListResponse {
  items: InboxItem[]
  groups: InboxGroup[]
  total: number
  limit: number
  offset: number
  counts: {
    total: number
    unread: number
    by_type: Record<InboxType, number>
    by_priority: Record<InboxPriority, number>
  }
  filters: {
    types: InboxType[]
    read: InboxReadFilter | null
    priority: InboxPriority | null
  }
  summary: InboxSummary
  types: InboxTypeCount[]
  priorities: InboxPriorityCount[]
  generated_at: string
}

export interface InboxListParams {
  types?: InboxType[]
  read?: InboxReadFilter
  priority?: InboxPriority
  limit?: number
  offset?: number
}

export interface InboxReadResult {
  ok: boolean
  updated: number
  requested: number
  notifications: number
}

export const inboxApi = {
  list: (params?: InboxListParams) =>
    client
      .get<InboxListResponse>('/api/v3/inbox', {
        params: params
          ? {
              type: params.types?.length ? params.types.join(',') : undefined,
              read: params.read,
              priority: params.priority,
              limit: params.limit,
              offset: params.offset,
            }
          : undefined,
      })
      .then((r) => r.data),

  markRead: (id: string) =>
    client
      .post<InboxReadResult>(`/api/v3/inbox/${encodeURIComponent(id)}/read`)
      .then((r) => r.data),

  markReadBatch: (ids: string[]) =>
    client.post<InboxReadResult>('/api/v3/inbox/read', { ids }).then((r) => r.data),

  markAllRead: () =>
    client.post<{ ok: boolean; updated: number; notifications: number }>('/api/v3/inbox/read_all').then((r) => r.data),
}
