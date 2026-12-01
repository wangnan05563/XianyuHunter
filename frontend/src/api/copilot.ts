/**
 * FR-28 AI 副驾（只读）API 客户端（T06875）
 * 后端：/api/v3/copilot/{ask,tools}
 */
import client from './client'

export interface CopilotSource {
  kind: string
  table: string
  scope: string
  rows: number
  queried_at: string
}

export type CopilotDetail = Array<Record<string, unknown>> | Record<string, unknown>

export interface CopilotAnswer {
  answer: string
  sources: CopilotSource[]
  degraded: boolean
  tools_used: string[]
  details?: Record<string, CopilotDetail>
  latency_ms: number
}

export interface CopilotTool {
  name: string
  domain: string
  description: string
}

export const copilotApi = {
  async ask(payload: { question: string; top_n?: number }): Promise<CopilotAnswer> {
    const resp = await client.post('/api/v3/copilot/ask', payload)
    return resp.data
  },
  async getTools(): Promise<{ tools: CopilotTool[]; readonly: boolean }> {
    const resp = await client.get('/api/v3/copilot/tools')
    return resp.data
  },
}
