// FR-11 演练 2.0：五步报告与诊断包 API（对应后端 /api/rehearsal 与商品级触发端点）
import client from './client'

export type RehearsalStepStatus = 'passed' | 'failed' | 'skipped'

export interface RehearsalStep {
  key: string
  label: string
  status: RehearsalStepStatus
  duration_ms: number | null
  detail: string
  fail_reason: string | null
  screenshot: string | null
}

export interface RehearsalReport {
  report_id: string
  scope: 'task' | 'item'
  task_id: string | null
  item_id: string | null
  generated_at: string
  hard_stop_point: string
  guarantees: string[]
  steps: RehearsalStep[]
  extra: Record<string, unknown>
}

export interface RehearsalTriggerResult {
  ok: boolean
  item_id: string
  report_id: string
  message: string
}

export const rehearsalApi = {
  /** 商品级演练 2.0：真实浏览器链路到确认页、确认支付前硬中止（后台执行） */
  triggerItem: (itemId: string) =>
    client
      .post<RehearsalTriggerResult>(`/api/opportunities/${encodeURIComponent(itemId)}/rehearsal`)
      .then((r) => r.data),

  get: (reportId: string) =>
    client
      .get<RehearsalReport>(`/api/rehearsal/${encodeURIComponent(reportId)}`)
      .then((r) => r.data),

  listByItem: (itemId: string) =>
    client
      .get<{ reports: RehearsalReport[] }>('/api/rehearsal', { params: { item_id: itemId } })
      .then((r) => r.data.reports),

  /** 诊断包下载：axios blob + 隐藏 <a download>（与 export.ts 同一口径，带 Authorization 头） */
  downloadBundle: async (reportId: string): Promise<void> => {
    const resp = await client.get(`/api/rehearsal/${encodeURIComponent(reportId)}/bundle`, {
      responseType: 'blob',
    })
    const url = URL.createObjectURL(resp.data as Blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `rehearsal-${reportId.slice(0, 12)}.zip`
    document.body.appendChild(a)
    a.click()
    a.remove()
    URL.revokeObjectURL(url)
  },
}
