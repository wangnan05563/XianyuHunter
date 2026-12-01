/**
 * FR-17 熔断控制台 API 客户端
 * 后端：/api/v3/circuit/{status,release,history}
 */
import client from './client'

export type CircuitSourceKey =
  | 'consecutive_failures'
  | 'captcha_block'
  | 'abnormal_login'
  | 'task_failure_threshold'
  | 'global_pause'

export interface CircuitSource {
  key: CircuitSourceKey
  label: string
  description: string
  triggered: boolean
  scopes: string[]
  affected_task_ids: string[]
  affected_user_ids: string[]
  detail: Record<string, unknown>
  requires_confirm: boolean
}

export interface CircuitRampStatus {
  in_ramp: boolean
  remaining_sec: number
  rate_factor: number
}

export interface CircuitSnapshot {
  overall: 'open' | 'ramp' | 'closed'
  triggered_count: number
  affected_scopes: string[]
  sources: CircuitSource[]
  ramp: CircuitRampStatus
  generated_at: string
}

export interface CircuitHistoryItem {
  id: number
  source: CircuitSourceKey
  reason: string
  by: string
  actions: string[]
  ramp_seconds: number
  message: string
  created_at: string
}

export interface CircuitReleaseResult {
  status: 'released' | 'confirmation_required'
  requires_confirmation: boolean
  message?: string
  source?: CircuitSourceKey
  actions?: string[]
  ramp?: CircuitRampStatus
  audit_entries: number
}

export const circuitApi = {
  async getStatus(): Promise<{ status: string; circuit: CircuitSnapshot }> {
    const resp = await client.get('/api/v3/circuit/status')
    return resp.data
  },
  async release(payload: {
    source: CircuitSourceKey
    reason: string
    confirm: boolean
  }): Promise<CircuitReleaseResult> {
    const resp = await client.post('/api/v3/circuit/release', payload)
    return resp.data
  },
  async getHistory(limit = 30): Promise<{ items: CircuitHistoryItem[]; count: number }> {
    const resp = await client.get('/api/v3/circuit/history', { params: { limit } })
    return resp.data
  },
}
