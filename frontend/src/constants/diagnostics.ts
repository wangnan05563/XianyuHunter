/**
 * 自愈步骤执行状态（T08694）
 *
 * 属于诊断域的词表：与订单/任务状态同词不同义，不能借用 ORD_* / TASK_*。
 * 放在 constants 而不是 api/diagnostics.ts，避免用例 vi.mock 整个 api 模块时
 * 把常量一并抹掉（组件读到 undefined 会在渲染历史步骤时崩）。
 */
export const DIAG_STEP_STATUS = {
  PASSED: 'passed',
  FAILED: 'failed',
  SKIPPED: 'skipped',
} as const

export type DiagStepStatus = (typeof DIAG_STEP_STATUS)[keyof typeof DIAG_STEP_STATUS]
