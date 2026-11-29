import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { App as AntApp } from 'antd'

const context = vi.hoisted(() => ({
  status: null as unknown,
  loading: false,
  error: null as string | null,
  refresh: vi.fn(),
  applyChanges: vi.fn(),
}))

vi.mock('../../../contexts/GlobalPauseContext', () => ({
  useGlobalPause: () => context,
  describePausedScopes: () => '全局运行正常',
}))

import GlobalPausePanel from '../GlobalPausePanel'

const STATUS = {
  scopes: [
    { scope: 'collect', label: '采集', paused: false, reason: '', updated_at: null, updated_by: '' },
    { scope: 'evaluate', label: '评估', paused: false, reason: '', updated_at: null, updated_by: '' },
    { scope: 'execute', label: '执行', paused: false, reason: '', updated_at: null, updated_by: '' },
  ],
  paused_scopes: [],
  any_paused: false,
  summary: '全局运行正常',
  revision: 1,
  generated_at: '2026-11-29T10:00:00',
}

describe('GlobalPausePanel', () => {
  beforeEach(() => {
    context.status = STATUS
    context.loading = false
    context.error = null
    context.refresh = vi.fn().mockResolvedValue(undefined)
    context.applyChanges = vi.fn().mockResolvedValue({
      status: 'applied',
      requires_confirmation: false,
      message: 'ok',
      changes: [{ scope: 'collect', paused: true }],
      risk: STATUS,
      audit_entries: 1,
    })
  })

  it('暂停采集时要求原因并把变更交给全局上下文', async () => {
    render(
      <AntApp>
        <GlobalPausePanel />
      </AntApp>,
    )

    expect(screen.getByTestId('global-pause-panel')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('switch', { name: '采集全局暂停' }))
    fireEvent.change(screen.getByPlaceholderText(/平台风控告警/), {
      target: { value: '平台风控告警，先停采集' },
    })
    fireEvent.click(screen.getByRole('button', { name: '应用变更' }))

    await waitFor(() => {
      expect(context.applyChanges).toHaveBeenCalledWith(
        [{ scope: 'collect', paused: true }],
        '平台风控告警，先停采集',
        false,
      )
    })
  })
})
