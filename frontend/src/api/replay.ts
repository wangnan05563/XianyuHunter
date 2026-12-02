// FR-13 执行回放（T06791）：trace_id 串起采集→评估→决策→执行→通知，
// 支持脱敏诊断包导出与防篡改摘要校验（对应后端 /api/replay）。
import client from './client'

export type ReplayStepStatus = 'passed' | 'failed' | 'skipped'

export interface ReplayStep {
  key: string
  label: string
  status: ReplayStepStatus
  duration_ms: number
  error_code: string | null
  operator: string | null
  event_ids: number[]
}

export interface ReplayData {
  version: string
  trace_id: string | null
  task_id: string
  run_id: string | null
  generated_at: string
  run_status: string | null
  started_at: string | null
  finished_at: string | null
  steps: ReplayStep[]
  evidence: {
    events: Array<Record<string, unknown>>
    orders: Array<Record<string, unknown>>
  }
  summary: { event_count: number; failed_steps: string[] }
  digest: string
}

export interface ReplayView {
  replay: ReplayData
  intact: boolean
  source?: 'stored' | 'built'
}

export interface ReplayHistoryItem {
  trace_id: string | null
  generated_at: string
  run_status: string | null
  failed_steps: string[]
  intact: boolean
}

export interface ReplayBundleFile {
  name: string
  size_bytes: number
  sha256: string
}

export interface ReplayBundlePreview {
  trace_id: string | null
  intact: boolean
  files: ReplayBundleFile[]
  privacy: {
    chat_bodies_omitted: number
    cookies_address_chat_exported: boolean
    value_level_pii_masking: boolean
    note: string
  }
}

export const replayApi = {
  build: (taskId: string, traceId?: string) =>
    client
      .post<ReplayView>('/api/replay/build', { task_id: taskId, trace_id: traceId })
      .then((r) => r.data),

  latest: (taskId: string) =>
    client
      .get<ReplayView>('/api/replay/latest', { params: { task_id: taskId } })
      .then((r) => r.data),

  get: (traceId: string) =>
    client
      .get<ReplayView>(`/api/replay/${encodeURIComponent(traceId)}`)
      .then((r) => r.data),

  history: (taskId: string) =>
    client
      .get<{ replays: ReplayHistoryItem[] }>(`/api/replay/history/${encodeURIComponent(taskId)}`)
      .then((r) => r.data.replays),

  /** FR-31 导出前预览：文件清单/大小/SHA256 与聊天正文剔除统计（不含正文） */
  previewBundle: (traceId: string) =>
    client
      .get<ReplayBundlePreview>(`/api/replay/${encodeURIComponent(traceId)}/bundle/preview`)
      .then((r) => r.data),

  /** 脱敏诊断包下载（blob + <a download>，与 rehearsal 同口径） */
  downloadBundle: async (traceId: string): Promise<void> => {
    const resp = await client.get(`/api/replay/${encodeURIComponent(traceId)}/bundle`, {
      responseType: 'blob',
    })
    const url = URL.createObjectURL(resp.data as Blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `replay-${traceId.slice(0, 12)}.zip`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  },
}
