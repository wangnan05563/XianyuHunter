import { Tooltip } from 'antd'
import type { TaskExecutionStage, TaskExecutionState } from '../../api'
import { TASK_EXECUTION_STAGE_STATUS } from '../../api/types'
import { formatMilliDuration } from '../../utils/timeFormat'

const stageStatusLabels: Record<TaskExecutionStage['status'], string> = {
  pending: '等待',
  running: '进行中',
  done: '已完成',
  failed: '失败',
  skipped: '已跳过',
}

function stageMark(stage: TaskExecutionStage): string {
  if (stage.status === TASK_EXECUTION_STAGE_STATUS.DONE) return '✓'
  if (stage.status === TASK_EXECUTION_STAGE_STATUS.FAILED) return '!'
  if (stage.status === TASK_EXECUTION_STAGE_STATUS.SKIPPED) return '–'
  return ''
}

interface TaskExecutionStepperProps {
  readonly state?: TaskExecutionState | null
  readonly compact?: boolean
}

export function TaskExecutionStepper({ state, compact = false }: TaskExecutionStepperProps) {
  if (!state) {
    return <span className="xh-task-execution-empty">暂无运行记录</span>
  }

  const failedStage = state.stages.find(
    (stage) => stage.status === TASK_EXECUTION_STAGE_STATUS.FAILED,
  )
  return (
    <div className={`xh-task-execution${compact ? ' xh-task-execution--compact' : ''}`}>
      <ol className="xh-task-execution-steps" aria-label="任务执行阶段" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
        {state.stages.map((stage) => {
          const failureSuffix = stage.failure_reason ? `，失败原因：${stage.failure_reason}` : ''
          const detail = `${stage.label}：${stageStatusLabels[stage.status]}，耗时 ${formatMilliDuration(stage.duration_ms)}${failureSuffix}`
          return (
            <Tooltip key={stage.key} title={detail}>
              <li
                className={`xh-task-execution-step xh-task-execution-step--${stage.status}${state.current_stage === stage.key ? ' xh-task-execution-step--current' : ''}`}
                aria-label={detail}
                data-status={stage.status}
              >
                <span className="xh-task-execution-mark" aria-hidden="true">{stageMark(stage)}</span>
                <span className="xh-task-execution-label">{stage.label}</span>
                <span className="xh-task-execution-duration">{formatMilliDuration(stage.duration_ms)}</span>
              </li>
            </Tooltip>
          )
        })}
      </ol>
      {failedStage && (
        <div className="xh-task-execution-failure" role="alert">
          {failedStage.label}失败：{failedStage.failure_reason || '未知原因'}
        </div>
      )}
    </div>
  )
}

