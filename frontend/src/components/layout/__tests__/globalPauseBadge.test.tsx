import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

const context = vi.hoisted(() => ({
  status: {
    scopes: [
      { scope: 'collect', label: '采集', paused: true, reason: '风控', updated_at: null, updated_by: '' },
      { scope: 'evaluate', label: '评估', paused: false, reason: '', updated_at: null, updated_by: '' },
      { scope: 'execute', label: '执行', paused: false, reason: '', updated_at: null, updated_by: '' },
    ],
    paused_scopes: ['collect'],
    any_paused: true,
    summary: '全局已暂停：采集',
    revision: 1,
    generated_at: null,
  },
  loading: false,
  error: null,
  refresh: vi.fn(),
  applyChanges: vi.fn(),
}))

vi.mock('../../../contexts/GlobalPauseContext', () => ({
  useGlobalPause: () => context,
  describePausedScopes: () => '全局已暂停：采集',
}))

import GlobalPauseBadge from '../GlobalPauseBadge'

describe('GlobalPauseBadge', () => {
  it('任一通道暂停时显示已暂停并有可读状态标签', () => {
    render(<GlobalPauseBadge />)
    expect(screen.getByTestId('global-pause-badge')).toBeInTheDocument()
    expect(screen.getByLabelText('全局暂停状态：全局已暂停：采集')).toBeInTheDocument()
    expect(screen.getByText('已暂停')).toBeInTheDocument()
  })
})
