// 今日简报 API 客户端（FR-01 / T08711）
// 后端：backend/xianyu_hunter/web/routes/stats_briefing.py
import client from './client'
import { filenameFromHeaders, readExportError } from '../utils/exportFeedback'

/** 今日简报的 5 个核心数字（口径见后端 _build_briefing） */
export interface BriefingMetrics {
  new_opportunities: number
  pending_decisions: number
  executed_today: number
  risk_blocked_today: number
  estimated_savings: number
}

/** 「建议优先处理」条目：来自低风险、未下单且有可省空间的商品 */
export interface BriefingRecommendedItem {
  item_id: string
  title: string
  price: number
  task_name: string
  target_price: number | null
  estimated_saving: number
  score: number
}

export interface BriefingEmptyState {
  title: string
  description: string
  action: { label: string; route: string }
}

export interface BriefingDataNotes {
  estimated_savings_samples: number
  estimated_savings_basis: string
  risk_blocked_basis: string
}

/** GET /api/briefing/today 的完整响应 */
export interface BriefingToday {
  date: string
  timezone: string
  headline: string
  metrics: BriefingMetrics
  recommended: BriefingRecommendedItem[]
  empty: boolean
  empty_state: BriefingEmptyState | null
  data_notes: BriefingDataNotes
  export: { markdown: string; filename: string }
  generated_at: string
}

/** 简报导出结果：blob 由调用方触发下载，filename 优先取后端 Content-Disposition */
export interface BriefingExport {
  blob: Blob
  filename: string
}

export const briefingApi = {
  today: () => client.get<BriefingToday>('/api/briefing/today').then((r) => r.data),

  exportMarkdown: async (): Promise<BriefingExport> => {
    let resp
    try {
      resp = await client.get<Blob>('/api/briefing/today.md', {
        responseType: 'blob',
        timeout: 60000,
      })
    } catch (err) {
      throw await readExportError(err, '今日简报')
    }
    return {
      blob: resp.data,
      filename: filenameFromHeaders(resp.headers, 'xianyu-briefing.md'),
    }
  },
}
