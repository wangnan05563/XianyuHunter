import client from './client'

/** 行动中心统一收件箱（FR-22）的展示契约，与后端 api/v3/inbox 响应逐字段对齐。 */
export type InboxType = 'approval' | 'price' | 'account' | 'execution' | 'weekly'
export type InboxPriority = 'critical' | 'attention' | 'normal' | 'digest'
export type InboxReadFilter = 'unread' | 'read'

export interface InboxAction {
  action: 'approve' | 'dry_run' | 'pause' | 'retry' | 'self_heal' | 'view' | 'adjust_alert'
  label: string
  danger: boolean
  confirmation: 'none' | 'single' | 'double'
  requires_confirmation: boolean
  enabled: boolean
  disabled_reason: string | null
}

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
  actions?: InboxAction[]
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

export interface InboxActParams {
  action: InboxAction['action']
  confirm?: boolean
  confirmation_token?: string | null
  request_id?: string
  note?: string
}

export interface InboxActResponse {
  ok: boolean
  status: 'confirmation_required' | 'in_progress' | 'success' | 'failed' | 'rejected'
  status_label?: string
  requires_confirmation: boolean
  confirmation_level?: InboxAction['confirmation']
  confirmation_token?: string | null
  expires_at?: string | null
  trace_id?: string | null
  request_id?: string
  action: InboxAction['action']
  action_label: string
  item_id: string
  message: string
  result?: Record<string, unknown>
  error_code?: string | null
  item_status?: 'open' | 'acted' | null
  idempotent?: boolean
  audit_url?: string
  finished_at?: string | null
}

export interface InboxAuditResponse {
  trace_id: string
  action: InboxAction['action']
  action_label: string
  status: string
  status_label: string
  confirmation_level: InboxAction['confirmation']
  item_id: string
  item_key: string
  item_type: InboxType
  payload: Record<string, unknown>
  result: Record<string, unknown>
  error_code: string | null
  error_message: string | null
  started_at: string
  finished_at: string | null
  redacted: boolean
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

  act: (id: string, params: InboxActParams) =>
    client
      .post<InboxActResponse>(`/api/v3/inbox/${encodeURIComponent(id)}/act`, params)
      .then((r) => r.data),

  audit: (traceId: string) =>
    client
      .get<InboxAuditResponse>(`/api/v3/audit/${encodeURIComponent(traceId)}`)
      .then((r) => r.data),
}
