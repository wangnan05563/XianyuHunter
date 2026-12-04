import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'
import { MemoryRouter } from 'react-router-dom'
import { ThemeProvider } from '../../../contexts/ThemeContext'

const chatbot = vi.hoisted(() => ({
  listSessions: vi.fn(),
  listMessages: vi.fn(),
  createSession: vi.fn(),
  deleteSession: vi.fn(),
  toggleFavorite: vi.fn(),
  recallMessage: vi.fn(),
  triggerEscalation: vi.fn(),
  listFAQ: vi.fn(),
  getWelcome: vi.fn(),
  submitFeedback: vi.fn(),
}))
const ai = vi.hoisted(() => ({ getConfig: vi.fn(), listModels: vi.fn() }))

vi.mock('../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api')>()
  return { ...actual, chatbotApi: { ...actual.chatbotApi, ...chatbot } }
})
vi.mock('../../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../api')>()
  return { ...actual, aiApi: { ...actual.aiApi, getConfig: ai.getConfig, listModels: ai.listModels } }
})

Object.defineProperty(HTMLElement.prototype, 'scrollTo', { value: vi.fn(), writable: true })

import Chatbot from '../index'

const wrap = (node: React.ReactNode) => render(
  <ThemeProvider>
    <MemoryRouter><AntApp>{node}</AntApp></MemoryRouter>
  </ThemeProvider>,
)

beforeEach(() => {
  chatbot.listSessions.mockReset().mockResolvedValue({
    total: 1,
    items: [{
      id: 's1', title: '标题优化咨询', status: 'active', message_count: 2,
      created_at: '2026-11-27T09:00:00', updated_at: '2026-11-27T09:05:00',
      last_active_at: '2026-11-27T09:05:00', is_favorite: 1,
    }],
  })
  chatbot.listMessages.mockReset().mockResolvedValue({
    total: 2,
    items: [
      {
        id: 'm1', session_id: 's1', role: 'user', content: '标题怎么写更好卖？',
        created_at: '2026-11-27T09:00:00', status: 'sent',
      },
      {
        id: 'm2', session_id: 's1', role: 'assistant',
        content: '建议突出成色与配件，例如「95新 全套包装」。',
        created_at: '2026-11-27T09:01:00', degraded: false, tokens_used: 20,
        sources: [{ index: 1, file: 'docs/chatbot.md', section: '标题', line_start: 1, line_end: 3, similarity: 0.9 }],
      },
    ],
  })
  chatbot.createSession.mockReset().mockResolvedValue({ id: 's2', title: '新会话' })
  chatbot.deleteSession.mockReset().mockResolvedValue({ ok: true })
  chatbot.toggleFavorite.mockReset().mockResolvedValue({ ok: true })
  chatbot.recallMessage.mockReset().mockResolvedValue({ ok: true })
  chatbot.triggerEscalation.mockReset().mockResolvedValue({ ok: true })
  chatbot.listFAQ.mockReset().mockResolvedValue([
    { id: 1, question: '怎么设置价格策略？', answer: '在配置-价格策略中设置。', category: '配置' },
  ])
  chatbot.getWelcome.mockReset().mockResolvedValue({ message: '你好，我是闲鱼助手' })
  chatbot.submitFeedback.mockReset().mockResolvedValue({ ok: true })
  ai.getConfig.mockReset().mockResolvedValue({ enabled: true, model: 'qwen', embedding_model: 'bge' })
  ai.listModels.mockReset().mockResolvedValue({ models: [{ id: 'qwen', name: 'Qwen' }] })
})

describe('AI 客服页首屏', () => {
  it('渲染会话列表与历史消息', async () => {
    wrap(<Chatbot />)
    await waitFor(() => expect(screen.getByTestId('chatbot-page')).toBeInTheDocument())
    await waitFor(() => expect(chatbot.listSessions).toHaveBeenCalled())
    await waitFor(() => expect(chatbot.listMessages).toHaveBeenCalledWith('s1', 50))
  })
})
