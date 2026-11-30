import { Tooltip } from 'antd'
import type { TaskExecutionStage, TaskExecutionState } from '../../api'

const stageStatusLabels: Record<TaskExecutionStage['status'], string> = {
  pending: '等待',
  running: '进行中',
  done: '已完成',
  failed: '失败',
  skipped: '已跳过',
}

function formatDuration(durationMs: number): string {
  if (durationMs < 1000) return `${durationMs}ms`
  return `${(durationMs / 1000).toFixed(durationMs < 10000 ? 1 : 0)}s`
}

function stageMark(stage: TaskExecutionStage): string {
  if (stage.status === 'done') return '✓'
  if (stage.status === 'failed') return '!'
  if (stage.status === 'skipped') return '–'
  return ''
}

interface TaskExecutionStepperProps {
  state?: TaskExecutionState | null
  compact?: boolean
}

export function TaskExecutionStepper({ state, compact = false }: TaskExecutionStepperProps) {
  if (!state) {
    return <span className="xh-task-execution-empty">暂无运行记录</span>
  }

  const failedStage = state.stages.find((stage) => stage.status === 'failed')
  return (
    <div className={`xh-task-execution${compact ? ' xh-task-execution--compact' : ''}`}>
      <div className="xh-task-execution-steps" role="list" aria-label="任务执行阶段">
        {state.stages.map((stage) => {
          const detail = `${stage.label}：${stageStatusLabels[stage.status]}，耗时 ${formatDuration(stage.duration_ms)}${stage.failure_reason ? `，失败原因：${stage.failure_reason}` : ''}`
          return (
            <Tooltip key={stage.key} title={detail}>
              <div
                className={`xh-task-execution-step xh-task-execution-step--${stage.status}${state.current_stage === stage.key ? ' xh-task-execution-step--current' : ''}`}
                role="listitem"
                tabIndex={0}
                aria-label={detail}
                data-status={stage.status}
              >
                <span className="xh-task-execution-mark" aria-hidden="true">{stageMark(stage)}</span>
                <span className="xh-task-execution-label">{stage.label}</span>
                <span className="xh-task-execution-duration">{formatDuration(stage.duration_ms)}</span>
              </div>
            </Tooltip>
          )
        })}
      </div>
      {failedStage && (
        <div className="xh-task-execution-failure" role="alert">
          {failedStage.label}失败：{failedStage.failure_reason || '未知原因'}
        </div>
      )}
    </div>
  )
}
