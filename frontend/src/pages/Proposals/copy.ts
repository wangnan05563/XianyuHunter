/**
 * T06880 提案审批页文案。
 *
 * 独立于全局 locales 层：该页随四期任务单独交付，避免依赖尚在迁移中的
 * locales 目录；后续 NFR-14 统一迁移时可将此表并入 locales。
 */
export const PROPOSAL_COPY = {
  title: '提案审批中心',
  subtitle: '审阅 AI 生成的配置修改、任务暂停与演练提案；未确认前不会写入任何配置。',
  refresh: '刷新',
  filterLabel: '状态筛选',
  all: '全部',
  empty: '暂无提案',
  loadFailed: '提案列表加载失败',
  detailFailed: '提案详情加载失败',
  detailTitle: '提案详情',
  view: '查看详情',
  close: '关闭',
  confirm: '确认执行',
  reject: '拒绝提案',
  rejectConfirm: '拒绝后该提案不可再执行，确定拒绝？',
  tokenLabel: '一次性确认令牌',
  tokenPlaceholder: '粘贴生成提案时返回的令牌',
  tokenHint: '令牌只在生成响应中出现一次；本页不会持久化任何令牌。',
  tokenRequired: '请先粘贴一次性确认令牌',
  titleColumn: '提案标题',
  actionColumn: '操作',
  diffTitle: 'Diff',
  expiresIn: '剩余 {seconds} 秒',
  expiresUnknown: '有效期未知',
  expiredHint: '提案已过期，请重新生成后再确认。',
  confirmOk: '提案已执行并进入审计。',
  rejectOk: '提案已拒绝。',
  confirmFailed: '确认失败',
  rejectFailed: '拒绝失败',
  sensitiveNote: '敏感值已在服务端脱敏；空值不代表原始值为空。',
  diffPath: '配置路径',
  diffOp: '操作',
  diffOld: '原值',
  diffNew: '新值',
  diffEmpty: '无差异项',
  impact: '影响范围',
  undo: '撤销方式',
  undoMethod: '撤销方法',
  undoTask: '关联任务',
  undoItems: '关联商品',
  undoBackup: '备份提示',
  undoOriginals: '原始值',
  result: '执行结果',
  error: '失败原因',
  created: '创建时间',
  expiresAt: '过期时间',
  source: '来源',
  kind: '提案类型',
  statusLabel: '状态',
  retry: '重试',
  cancel: '取消',
} as const

export type ProposalCopyKey = keyof typeof PROPOSAL_COPY

/** 提案状态字面值（T08694）：筛选、标签、详情分支统一引用，避免裸写导致静默漂移 */
export const PROPOSAL_STATUS = {
  PENDING: 'pending',
  EXPIRED: 'expired',
  EXECUTED: 'executed',
  CONFIRMED: 'confirmed',
  FAILED: 'failed',
  REJECTED: 'rejected',
} as const

export const PROPOSAL_STATUS_LABEL: Record<string, string> = {
  pending: '待确认',
  expired: '已过期',
  executed: '已执行',
  confirmed: '已确认',
  failed: '执行失败',
  rejected: '已拒绝',
}

export const PROPOSAL_KIND_LABEL: Record<string, string> = {
  config_change: '配置修改',
  task_pause: '任务暂停',
  dry_run: '演练',
}

export const PROPOSAL_OP_LABEL: Record<string, string> = {
  add: '新增',
  modify: '修改',
  remove: '删除',
}

export const PROPOSAL_ERROR_FALLBACK: Record<number, string> = {
  403: '确认令牌无效或已失效，请重新生成提案。',
  409: '提案已被处理或已执行，请刷新后重试。',
  410: '提案已过期，请重新生成。',
  404: '提案不存在。',
}

/** 支持 `{name}` 插值的最小文案读取器。 */
export function pc(key: ProposalCopyKey, vars?: Record<string, string | number>): string {
  const template: string = PROPOSAL_COPY[key]
  if (!vars) return template
  return template.replaceAll(/\{(\w+)\}/g, (_, name: string) => String(vars[name] ?? `{${name}}`))
}
