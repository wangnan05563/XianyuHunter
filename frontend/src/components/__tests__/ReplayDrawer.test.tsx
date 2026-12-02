/**
 * FR-31 回放抽屉导出前预览（T06882）
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { message } from 'antd'
import type { ReplayData } from '../../api/replay'

const { mockLatest, mockPreview, mockDownload } = vi.hoisted(() => ({
  mockLatest: vi.fn(),
  mockPreview: vi.fn(),
  mockDownload: vi.fn(),
}))

vi.mock('../../api/replay', () => ({
  replayApi: {
    latest: (...args: unknown[]) => mockLatest(...args),
    get: vi.fn(),
    build: vi.fn(),
    previewBundle: (...args: unknown[]) => mockPreview(...args),
    downloadBundle: (...args: unknown[]) => mockDownload(...args),
  },
}))

import ReplayDrawer from '../ReplayDrawer'

function makeReplay(): ReplayData {
  return {
    version: '1',
    trace_id: 'trace-1',
    task_id: 't1',
    run_id: 'r1',
    generated_at: '2026-12-02T08:00:00Z',
    run_status: 'passed',
    started_at: '2026-12-02T07:59:00Z',
    finished_at: '2026-12-02T08:00:00Z',
    steps: [
      {
        key: 'capture', label: '采集', status: 'passed', duration_ms: 12,
        error_code: null, operator: 'system', event_ids: [1],
      },
    ],
    evidence: { events: [], orders: [] },
    summary: { event_count: 1, failed_steps: [] },
    digest: 'digest-1',
  }
}

function makePreview() {
  return {
    trace_id: 'trace-1',
    intact: true,
    files: [
      { name: 'replay.json', size_bytes: 120, sha256: 'a'.repeat(64) },
      { name: 'replay.md', size_bytes: 900, sha256: 'b'.repeat(64) },
    ],
    privacy: {
      chat_bodies_omitted: 3,
      cookies_address_chat_exported: false,
      value_level_pii_masking: true,
      note: '导出包默认剔除聊天正文，值级脱敏覆盖凭据/手机号/邮箱/身份证/地址',
    },
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  mockLatest.mockResolvedValue({ replay: makeReplay(), intact: true })
  mockPreview.mockResolvedValue(makePreview())
  mockDownload.mockResolvedValue(undefined)
})

afterEach(() => {
  message.destroy()
})

describe('ReplayDrawer 导出前预览', () => {
  it('展示脱敏统计与文件清单，确认后才下载 zip', async () => {
    render(<ReplayDrawer open taskId="t1" onClose={() => {}} />)
    await screen.findByText(/执行回放/)

    fireEvent.click(screen.getByRole('button', { name: /导出脱敏诊断包/ }))
    await waitFor(() => expect(mockPreview).toHaveBeenCalledWith('trace-1'))

    expect(await screen.findByText('导出前预览')).toBeInTheDocument()
    expect(screen.getByText('3 条')).toBeInTheDocument()
    expect(screen.getByText('replay.json')).toBeInTheDocument()
    expect(screen.getByText('replay.md')).toBeInTheDocument()
    expect(mockDownload).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: '确认导出' }))
    await waitFor(() => expect(mockDownload).toHaveBeenCalledWith('trace-1'))
  })

  it('预览返回 409 时禁止导出并展示中文提示', async () => {
    mockPreview.mockRejectedValue({ response: { status: 409 } })
    render(<ReplayDrawer open taskId="t1" onClose={() => {}} />)
    await screen.findByText(/执行回放/)

    fireEvent.click(screen.getByRole('button', { name: /导出脱敏诊断包/ }))

    expect(await screen.findByText('回放摘要校验失败，内容疑似被篡改，禁止导出')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '确认导出' })).not.toBeInTheDocument()
    expect(mockDownload).not.toHaveBeenCalled()
  })
})
