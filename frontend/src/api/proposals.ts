/**
 * FR-30 提案审批 API 客户端（T06880）
 * 后端：/api/v3/proposals 五端点（generate/list/get/confirm/reject）
 */
import client from './client'

export type ProposalKind = 'config_change' | 'task_pause' | 'dry_run'
export type ProposalStatus = 'pending' | 'expired' | 'executed' | 'confirmed' | 'failed' | 'rejected'

export interface ProposalDiffItem {
  path: string
  op: 'add' | 'modify' | 'remove' | string
  old: string
  new: string
}

export interface ProposalUndo {
  method?: string
  task_id?: string
  restore_status?: string
  item_ids?: string[]
  backup_hint?: string
  originals?: Record<string, string>
  [key: string]: unknown
}

export interface Proposal {
  id: string
  kind: ProposalKind | string
  source: string
  title: string
  status: ProposalStatus | string
  payload: Record<string, unknown>
  diff: ProposalDiffItem[]
  impact: string[]
  undo: ProposalUndo
  result: Record<string, unknown>
  error_message: string | null
  expires_at: string | null
  created_at: string | null
  decided_at: string | null
}

export interface ProposalListResponse {
  items: Proposal[]
  total: number
}

export interface ProposalGenerateResponse {
  proposal_id: string
  kind: string
  title: string
  status: string
  diff: ProposalDiffItem[]
  impact: string[]
  undo: ProposalUndo
  /** 仅生成响应返回一次，前端不得持久化 */
  confirm_token: string
  expires_in_minutes: number
  note: string
}

export interface ProposalConfirmResponse {
  proposal_id: string
  status: string
  result: Record<string, unknown>
  error: string | null
  audited: boolean
}

export const proposalApi = {
  async list(status?: string, limit = 50): Promise<ProposalListResponse> {
    const params: Record<string, string | number> = { limit }
    if (status) params.status = status
    const resp = await client.get('/api/v3/proposals', { params })
    return resp.data
  },

  async get(id: string): Promise<Proposal> {
    const resp = await client.get(`/api/v3/proposals/${encodeURIComponent(id)}`)
    return resp.data
  },

  async generate(payload: {
    kind: ProposalKind
    payload: Record<string, unknown>
    source?: string
  }): Promise<ProposalGenerateResponse> {
    const resp = await client.post('/api/v3/proposals/generate', payload)
    return resp.data
  },

  async confirm(id: string, token: string): Promise<ProposalConfirmResponse> {
    const resp = await client.post(
      `/api/v3/proposals/${encodeURIComponent(id)}/confirm`, { token },
    )
    return resp.data
  },

  async reject(id: string): Promise<{ proposal_id: string; status: string }> {
    const resp = await client.post(`/api/v3/proposals/${encodeURIComponent(id)}/reject`)
    return resp.data
  },
}
