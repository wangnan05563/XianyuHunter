import client from './client'
import type { Task, TaskCreateBody } from './types'

export type TaskTemplate = Required<TaskCreateBody> & {
  id: string
  icon: string
  category: string
  is_preset: boolean
  created_at?: string
}

export interface TemplateCreateBody extends TaskCreateBody {
  name: string
  icon?: string
  category?: string
}

const parseStringArray = (value: Task['exclude_words'] | undefined): string[] => {
  if (Array.isArray(value)) return value
  if (!value) return []
  try {
    const parsed: unknown = JSON.parse(value)
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === 'string') : []
  } catch {
    return []
  }
}

const parseJsonValue = <T,>(value: T | string | null | undefined): T | null => {
  if (value == null) return null
  if (typeof value !== 'string') return value
  try {
    return JSON.parse(value) as T
  } catch {
    return null
  }
}

export const templateToTaskCreate = (template: TaskTemplate, name = template.name): TaskCreateBody => ({
  keyword: template.keyword,
  name,
  min_price: template.min_price,
  max_price: template.max_price,
  max_publish_days: template.max_publish_days,
  mode: template.mode,
  region: template.region,
  exclude_words: template.exclude_words,
  search_filters: template.search_filters,
  cron: template.cron,
  use_cron: template.use_cron,
  interval_seconds: template.interval_seconds,
  jitter_seconds: template.jitter_seconds,
  quiet_hours_start: template.quiet_hours_start,
  quiet_hours_end: template.quiet_hours_end,
  dry_run: true,
  eval_threshold: template.eval_threshold,
  ai_prompt: template.ai_prompt,
  notify_bargain_only: template.notify_bargain_only,
  auto_buy_bargain_only: template.auto_buy_bargain_only,
  search_config: parseJsonValue(template.search_config),
  price_config: parseJsonValue(template.price_config),
  antidetect_config: parseJsonValue(template.antidetect_config),
  eval_config: parseJsonValue(template.eval_config),
})

export const taskToTemplateCreate = (task: Task): TemplateCreateBody => ({
  ...templateToTaskCreate(task as unknown as TaskTemplate, task.name || task.keyword),
  name: task.name || task.keyword,
  exclude_words: parseStringArray(task.exclude_words),
  search_filters: parseStringArray(task.search_filters),
  use_cron: Boolean(task.use_cron),
  notify_bargain_only: Boolean(task.notify_bargain_only),
  auto_buy_bargain_only: Boolean(task.auto_buy_bargain_only),
  dry_run: Boolean(task.dry_run),
  icon: '📋',
  category: '其他',
})

// 模板市场 API：预置模板只读，私有模板可增删
export const templateApi = {
  list: (category?: string) =>
    client.get<{ items: TaskTemplate[]; total: number }>(
      '/api/templates',
      { params: category && category !== '全部' ? { category } : undefined },
    ).then((r) => r.data),

  create: (body: TemplateCreateBody) =>
    client.post<{ ok: boolean; id: string; template: TaskTemplate }>('/api/templates', body).then((r) => r.data),

  delete: (id: string) =>
    client.delete<{ ok: boolean }>(`/api/templates/${id}`).then((r) => r.data),
}
