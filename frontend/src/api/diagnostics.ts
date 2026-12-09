import client from './client'

// ===== FR-16 统一诊断与自愈类型（与后端 modules/diagnostics.py 输出对齐）=====

export type DiagSeverity = 'critical' | 'warning' | 'info'

export type DiagIssue = {
  code: string
  severity: DiagSeverity
  profile: string
  reason: string
  self_healable: boolean
  step: string | null
  next_step: string
}

export type DiagProfiles = {
  file: {
    exists: boolean
    path: string
    mtime: string | null
    count: number
    missing_key: string[]
    error?: string
    token: { found: boolean; age_seconds?: number; expired?: boolean; error?: string }
  }
  db: { count: number; latest_updated_at: string | null; latest_age_sec: number | null; missing_key: string[] }
  session: { exists: boolean; status: string | null; last_login_age_sec: number | null; last_active_age_sec: number | null }
  layers: { name?: string; valid?: boolean; error?: string }[] | null
}

/** 自愈步骤执行状态（T08694）：属于诊断域，与订单/任务状态同词不同义 */
export const DIAG_STEP_STATUS = {
  PASSED: 'passed',
  FAILED: 'failed',
  SKIPPED: 'skipped',
} as const

export type DiagStep = {
  step: string
  label: string
  status: (typeof DIAG_STEP_STATUS)[keyof typeof DIAG_STEP_STATUS]
  detail: string
  duration_ms: number
}

export type DiagSummary = {
  issue_count: number
  critical: number
  self_healable: number
  steps_passed?: number
  steps_failed?: number
  can_run?: boolean
}

export type DiagProfilesResult = {
  user_id: string
  profiles: Omit<DiagProfiles, 'cookies_source'>
  issues: DiagIssue[]
  summary: { issue_count: number; critical: number; self_healable: number }
}

export type DiagRunResult = {
  version: string
  user_id: string
  generated_at: string
  heal: boolean
  profiles: Omit<DiagProfiles, 'cookies_source'>
  issues: DiagIssue[]
  steps: DiagStep[]
  summary: DiagSummary
  next_steps: string[]
}

export type DiagHistoryRun = {
  generated_at: string
  user_id: string
  heal: boolean
  summary: DiagSummary
  steps: { step: string; status: string; detail: string }[]
  event_created_at: string
}

export const diagnosticsApi = {
  getProfiles: () =>
    client.get<DiagProfilesResult>('/api/diagnostics/profiles').then((r) => r.data),
  run: (heal: boolean) =>
    client.post<DiagRunResult>('/api/diagnostics/run', { heal }).then((r) => r.data),
  getHistory: (limit = 5) =>
    client.get<{ runs: DiagHistoryRun[] }>('/api/diagnostics/history', { params: { limit } }).then((r) => r.data),
}
