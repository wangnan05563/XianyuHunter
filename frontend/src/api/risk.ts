// FR-05 全局三通道暂停 API
// 采集/评估/执行各自独立，但共用一份整机状态；顶栏、账号页、任务页都读同一接口。

import client from './client'

export type RiskScope = 'collect' | 'evaluate' | 'execute'

export interface RiskScopeState {
  scope: RiskScope
  label: string
  paused: boolean
  reason: string
  updated_at: string | null
  updated_by: string
}

export interface RiskStatus {
  scopes: RiskScopeState[]
  paused_scopes: RiskScope[]
  any_paused: boolean
  summary: string
  revision: number
  generated_at: string | null
}

export interface RiskScopeMeta {
  scope: RiskScope
  label: string
  description: string
}

export interface RiskStatusResponse {
  status: string
  risk: RiskStatus
  scopes: RiskScopeMeta[]
}

export interface RiskPauseChange {
  scope: RiskScope
  paused: boolean
}

export interface RiskPauseResponse {
  status: 'applied' | 'confirmation_required'
  requires_confirmation: boolean
  message: string
  changes: RiskPauseChange[]
  risk: RiskStatus
  audit_entries: number
}

export const riskApi = {
  getStatus: async (): Promise<RiskStatusResponse> => {
    const { data } = await client.get<RiskStatusResponse>('/api/v3/risk/status')
    return data
  },
  pause: async (
    changes: RiskPauseChange[],
    reason: string,
    confirm = false,
  ): Promise<RiskPauseResponse> => {
    const { data } = await client.post<RiskPauseResponse>('/api/v3/risk/pause', {
      changes,
      reason,
      confirm,
    })
    return data
  },
}
