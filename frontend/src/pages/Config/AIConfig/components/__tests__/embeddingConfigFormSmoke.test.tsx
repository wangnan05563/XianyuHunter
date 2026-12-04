import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

import EmbeddingConfigForm from '../EmbeddingConfigForm'

const BASE = {
  embedding_base_url: '', embedding_model: 'BAAI/bge-small-zh-v1.5', embedding_dimensions: 512,
  embedding_api_key: '', embedding_preset_id: 'python-local',
} as never

function makeProps(config: unknown) {
  return {
    config,
    onConfigChange: vi.fn(),
    showApiKey: false,
    onToggleShowApiKey: vi.fn(),
    onApplyPreset: vi.fn(),
    testing: false,
    testResult: null,
    onTestConnection: vi.fn(),
  }
}

describe('Embedding 配置表单', () => {
  it('本地模式展示提示与预设并触发测试', () => {
    const props = makeProps(BASE)
    render(<EmbeddingConfigForm {...props} />)
    expect(screen.getByText('当前使用 Python 本地推理')).toBeInTheDocument()
    expect(screen.getByTestId('embedding-preset-local')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('embedding-preset-openai'))
    expect(props.onApplyPreset).toHaveBeenCalledWith('openai')
  })

  it('复用模式与远程模式展示不同提示和测试结果', () => {
    const inheritProps = makeProps({ embedding_base_url: '', embedding_model: '', embedding_dimensions: undefined })
    const { unmount } = render(<EmbeddingConfigForm {...inheritProps} />)
    expect(screen.getByText('当前复用 LLM 配置')).toBeInTheDocument()
    unmount()

    const remoteProps = makeProps({
      ...BASE,
      embedding_base_url: 'https://api.openai.com/v1',
      embedding_model: 'text-embedding-3-small',
      embedding_api_key: 'sk-test',
    })
    render(<EmbeddingConfigForm {...remoteProps} testResult={{ success: false, text: '连接失败' }} />)
    expect(screen.getByTestId('ai-embedding-test-result')).toBeInTheDocument()
  })
})
