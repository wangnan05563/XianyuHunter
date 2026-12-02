/**
 * FR-31 诊断包导出前预览 API 契约（T06882）
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'

const { getMock } = vi.hoisted(() => ({ getMock: vi.fn() }))

vi.mock('../client', () => ({ default: { get: getMock } }))

import { replayApi } from '../replay'

beforeEach(() => {
  getMock.mockReset()
})

describe('replayApi.previewBundle', () => {
  it('按 trace_id 编码请求预览端点并返回剔除统计', async () => {
    getMock.mockResolvedValue({
      data: {
        trace_id: 'trace/1',
        intact: true,
        files: [{ name: 'replay.json', size_bytes: 120, sha256: 'abc' }],
        privacy: {
          chat_bodies_omitted: 3,
          cookies_address_chat_exported: false,
          value_level_pii_masking: true,
          note: '已脱敏',
        },
      },
    })

    const result = await replayApi.previewBundle('trace/1')

    expect(getMock).toHaveBeenCalledWith('/api/replay/trace%2F1/bundle/preview')
    expect(result.privacy.chat_bodies_omitted).toBe(3)
    expect(result.files[0].name).toBe('replay.json')
  })
})
