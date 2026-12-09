import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { ThemeProvider } from '../../../contexts/ThemeContext'

const mocks = vi.hoisted(() => ({
  getConfig: vi.fn(), getKBStatus: vi.fn(), listKBVersions: vi.fn(), listFAQ: vi.fn(), listAuditLogs: vi.fn(),
}))

vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, chatbotApi: { ...actual.chatbotApi, ...mocks } }
})

import ChatbotConfig from '../Config'
import { useChatbotConfigStore } from '@/stores/chatbotConfigStore'

const wrap = (node: React.ReactNode) => render(
  <ThemeProvider><MemoryRouter><AntApp>{node}</AntApp></MemoryRouter></ThemeProvider>,
)

beforeEach(() => {
  mocks.getConfig.mockReset().mockResolvedValue({
    enabled: true, max_history_turns: 6, session_timeout_min: 30, welcome_message: '',
    rag: { top_k: 4, similarity_threshold: 0.5, max_context_chars: 3000 },
    llm: { model: 'gpt-4o', temperature: 0.2, max_tokens: 1024, http_timeout_sec: 30, first_token_timeout_sec: 8, vision_model: '' },
    agent: { enable_tools: true, max_tool_rounds: 3, tool_trigger_mode: 'auto' },
    kb: { auto_update_enabled: false, update_interval_hours: 24 },
    escalation: { feedback_threshold: 3, feedback_window_min: 60, contact: '', sanitize_pii: true },
  })
  useChatbotConfigStore.setState({ config: null, original: null, loading: false, error: null })
  mocks.getKBStatus.mockReset().mockResolvedValue({
    current_version: 'kb-1', chunk_count: 120, last_build_at: '2026-11-27 08:00:00',
    building: false, status: 'success', progress: null,
  })
  mocks.listKBVersions.mockReset().mockResolvedValue([
    { id: 'kb-1', snapshot_path: 'kb/1', doc_hash: 'abc', chunk_count: 120, failed_chunk_count: 0,
      build_type: 'build', status: 'success', is_current: true, created_at: '2026-11-27 08:00:00' },
  ])
  mocks.listFAQ.mockReset().mockResolvedValue([
    { id: 1, question: '怎么设置价格策略？', answer: '在配置页设置。', category: '配置', enabled: true, is_quick_reply: true },
  ])
  mocks.listAuditLogs.mockReset().mockResolvedValue({
    items: [{ id: 1, action: 'rebuild', target: 'kb', source: 'admin', created_at: '2026-11-27 08:00:00' }],
    total: 1,
  })
})

describe('AI 客服配置页首屏', () => {
  it('渲染知识库状态、FAQ 与审计日志', async () => {
    wrap(<ChatbotConfig />)
    await waitFor(() => expect(screen.getByTestId('chatbot-config-page')).toBeInTheDocument())
    await waitFor(() => expect(mocks.getConfig).toHaveBeenCalled())
    await waitFor(() => expect(mocks.getKBStatus).toHaveBeenCalled())
    await waitFor(() => expect(mocks.listFAQ).toHaveBeenCalled())
    for (const name of ['RAG 检索', 'LLM 模型', 'AGENT 工具', '知识库管理', 'FAQ 管理', '转人工', '向量库维护', '审计日志']) {
      fireEvent.click(screen.getByRole('tab', { name }))
    }
  }, 90000)
})
