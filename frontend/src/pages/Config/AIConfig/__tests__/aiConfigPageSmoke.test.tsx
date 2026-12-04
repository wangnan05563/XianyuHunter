import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

const apiMocks = vi.hoisted(() => ({
  getConfig: vi.fn(), getUsage: vi.fn(), putConfig: vi.fn(), putBudget: vi.fn(),
  testConnection: vi.fn(), testEmbedding: vi.fn(), listModels: vi.fn(),
}))

vi.mock('../../../../api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>()
  const a = actual as { aiApi: Record<string, unknown> }
  return { ...actual, aiApi: { ...a.aiApi, ...apiMocks } }
})

import AIConfig from '../index'

const CONFIG = {
  ai_enabled: true, base_url: 'https://api.openai.com/v1', api_key: 'sk-****', model: 'gpt-4o',
  vision_model: 'qwen-vl-max', preset_id: 'openai',
  embedding_base_url: '', embedding_model: 'BAAI/bge-small-zh-v1.5', embedding_dimensions: 512,
  embedding_api_key: '', embedding_preset_id: 'local',
}
const USAGE = {
  today: { total_calls: 37, total_tokens: 12800, total_cost_usd: 1.2, total_cost_cny: 8.6, by_endpoint: {}, by_model: {} },
  budget: { daily_token_limit: 500000, daily_cost_limit_usd: 5, rate_limit_per_min: 20, token_usage_pct: 10, cost_usage_pct: 20 },
  history: [],
}

beforeEach(() => {
  apiMocks.getConfig.mockReset().mockResolvedValue(CONFIG)
  apiMocks.getUsage.mockReset().mockResolvedValue(USAGE)
  apiMocks.listModels.mockReset().mockResolvedValue({ models: [{ id: 'gpt-4o', name: 'GPT-4o' }] })
  apiMocks.putConfig.mockReset().mockResolvedValue(CONFIG)
  apiMocks.testConnection.mockReset().mockResolvedValue({ success: true, message: 'ok', latency_ms: 10 })
  apiMocks.testEmbedding.mockReset().mockResolvedValue({ success: true, message: 'ok', dimensions: 512 })
})

describe('AI 配置页完整渲染', () => {
  it('渲染 AI 服务与 Embedding 两个页签', async () => {
    render(<MemoryRouter><AIConfig /></MemoryRouter>)
    await waitFor(() => expect(screen.getByTestId('ai-config-page')).toBeInTheDocument())
    await waitFor(() => expect(screen.getByText('今日调用')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('ai-test-connection'))
    await waitFor(() => expect(apiMocks.testConnection).toHaveBeenCalled())
    fireEvent.change(screen.getByLabelText('文本解析模型'), { target: { value: 'gpt-4o-mini' } })
    fireEvent.click(screen.getByTestId('ai-save-config'))
    await waitFor(() => expect(apiMocks.putConfig).toHaveBeenCalled())
    fireEvent.click(screen.getByTestId('ai-reset-config'))
    fireEvent.click(screen.getByRole('tab', { name: 'Embedding 向量服务配置' }))
    await waitFor(() => expect(screen.getByTestId('embedding-preset-local')).toBeInTheDocument())
    fireEvent.click(screen.getByTestId('ai-test-embedding'))
    await waitFor(() => expect(apiMocks.testEmbedding).toHaveBeenCalled())
  })
})
