import { describe, expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import type { TaskExecutionState } from '../../../api'
import { TaskExecutionStepper } from '../TaskExecutionStepper'

const state: TaskExecutionState = {
  run_id: 'run-1',
  status: 'error',
  current_stage: 'evaluate',
  started_at: '2026-11-30T00:00:00Z',
  updated_at: '2026-11-30T00:00:01Z',
  finished_at: '2026-11-30T00:00:01Z',
  stages: [
    { key: 'collect', label: '采集', status: 'done', duration_ms: 120, failure_reason: null },
    { key: 'dedup', label: '去重', status: 'done', duration_ms: 8, failure_reason: null },
    { key: 'evaluate', label: '评估', status: 'failed', duration_ms: 930, failure_reason: '评估服务不可用' },
    { key: 'decide', label: '决策', status: 'pending', duration_ms: 0, failure_reason: null },
    { key: 'execute', label: '执行', status: 'pending', duration_ms: 0, failure_reason: null },
    { key: 'review', label: '复盘', status: 'pending', duration_ms: 0, failure_reason: null },
  ],
}

describe('TaskExecutionStepper', () => {
  it('renders all six stages with duration and failure location', () => {
    render(<TaskExecutionStepper state={state} />)

    const list = screen.getByRole('list', { name: '任务执行阶段' })
    expect(within(list).getAllByRole('listitem')).toHaveLength(6)
    for (const label of ['采集', '去重', '评估', '决策', '执行', '复盘']) {
      expect(within(list).getByText(label)).toBeInTheDocument()
    }
    expect(screen.getByLabelText(/评估：失败，耗时 930ms，失败原因：评估服务不可用/)).toHaveClass('xh-task-execution-step--current')
    expect(screen.getByRole('alert')).toHaveTextContent('评估失败：评估服务不可用')
  })

  it('shows an explicit empty state before the first run', () => {
    render(<TaskExecutionStepper />)
    expect(screen.getByText('暂无运行记录')).toBeInTheDocument()
  })
})
