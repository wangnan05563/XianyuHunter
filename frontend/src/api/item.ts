import client from './client'
import type { ItemSummary } from './types'

// 价格走势快照点（GET /api/items/{id}/price-history，PRD FR-F1-2）
export type PriceHistoryPoint = { ts: string; price: number; source: string }

export type PriceRange = 7 | 30 | 90

export interface PriceSnapshotPoint {
  id: number | null
  ts: string | null
  price: number
  source: string | null
  source_label: string
}

export interface PriceDropPoint {
  ts: string | null
  previous_price: number
  price: number
  drop_amount: number
  drop_pct: number
  source: string | null
  source_label: string
}

export interface PriceBenchmark {
  price_type: 'listing'
  price_type_label: string
  tier: 'market' | 'reference' | 'unavailable'
  label: string
  window_days: PriceRange
  candidate_count: number
  matched_count: number
  sample_count: number
  excluded_count: number
  median_price: number | null
  p25_price: number | null
  p75_price: number | null
  min_price: number | null
  max_price: number | null
  current_percentile: number | null
  current_vs_median_pct: number | null
  updated_at: string | null
  confidence: {
    score: number
    label: string
    summary: string
    factors: Array<{
      label: string
      points: number
      max_points: number
      detail: string
    }>
  }
  match_summary: {
    task_id: string | null
    keyword: string | null
    modes: string[]
    description: string
  }
  outlier_rule: {
    method: string
    multiplier: number
    q1: number | null
    q3: number | null
    lower_bound: number | null
    upper_bound: number | null
    applied: boolean
    explanation: string
  }
  excluded_samples: Array<{
    item_id: string
    title: string
    price: number
    captured_at: string | null
    reason: string
  }>
  insufficient_reason: string | null
  note: string
}

export interface PriceIntelligence {
  item_id: string
  days: PriceRange
  price_type: 'listing'
  price_type_label: string
  sample_count: number
  total_sample_count: number
  sufficient: boolean
  insufficient_reason: string | null
  current_price: PriceSnapshotPoint | null
  range_low: PriceSnapshotPoint | null
  historical_low: PriceSnapshotPoint | null
  psychological_price: number | null
  psychological_price_source: string | null
  points: PriceSnapshotPoint[]
  drops: PriceDropPoint[]
  benchmark: PriceBenchmark
}

export interface PriceAlertConfig {
  item_id: string
  task_id: string
  item_threshold: number | null
  task_threshold: number
  effective_threshold: number
  source: 'item' | 'task' | 'default'
}

export interface EvidenceCardResult {
  card: {
    item_id: string
    title: string | null
    days: number
    generated_at: string
    price_type: string
    price_type_label: string
    current_price: { price: number | null; ts: string | null; source: string | null; source_label: string | null }
    benchmark: Record<string, unknown>
    historical_low: { price: number | null; ts: string | null; source_label: string | null } | null
    psychological_price: number | null
    sufficient: boolean
    insufficient_reason: string | null
    sources: { item_url: string; evidence_link: string; data_origin: string }
  }
  markdown: string
}

// 商品 API：提供商品摘要的单条与批量查询
export const itemApi = {
  summary: (itemId: string) =>
    client.get<ItemSummary>(`/api/items/${itemId}/summary`).then((r) => r.data),

  // 近 N 天价格走势（默认 30 天），无历史时 points 为空数组
  priceHistory: (itemId: string, days: number = 30) =>
    client.get<{ item_id: string; days: number; min_price: number | null; points: PriceHistoryPoint[] }>(
      `/api/items/${itemId}/price-history`,
      { params: { days } },
    ).then((r) => r.data),

  priceIntelligence: (itemId: string, days: PriceRange = 30, taskId?: string) =>
    client.get<PriceIntelligence>(`/api/v3/price-intelligence/${itemId}`, {
      params: { days, ...(taskId ? { task_id: taskId } : {}) },
    }).then((r) => r.data),

  getPriceAlertConfig: (itemId: string, taskId: string) =>
    client.get<PriceAlertConfig>(`/api/v3/price-intelligence/${itemId}/alert-config`, {
      params: { task_id: taskId },
    }).then((r) => r.data),

  updatePriceAlertConfig: (itemId: string, taskId: string, threshold: number | null) =>
    client.put<PriceAlertConfig>(`/api/v3/price-intelligence/${itemId}/alert-config`, { threshold }, {
      params: { task_id: taskId },
    }).then((r) => r.data),

  getEvidenceCard: (itemId: string, taskId: string | undefined, days: number) =>
    client.get<EvidenceCardResult>(`/api/v3/price-intelligence/${itemId}/evidence-card`, {
      params: { days, ...(taskId ? { task_id: taskId } : {}) },
    }).then((r) => r.data),

  batch: (ids: string[]) =>
    client.get<Record<string, ItemSummary>>('/api/items/batch', { params: { ids: ids.join(',') } }).then((r) => r.data),

  // 刷新单个商品详情：采集详情页并更新销售状态
  // 触发场景：链接点击异步刷新、官方采集、抢单失败回退
  // taskId 可选：items 表无记录时回填 task_links.display 使用
  // 返回完整采集字段：实时模式下前端用此结果直接更新 liveItemsRef，避免重新搜索覆盖采集结果
  refresh: (itemId: string, taskId?: string) =>
    client.post<{
      ok: boolean
      item_id: string
      is_sold: boolean
      title: string
      price: number
      brand: string
      seller_id: string
      region: string
      want_cnt: number
      view_cnt: number
      thumb_url: string
      image_urls: string[]
      publish_time: string | null
      seller_nick: string
      seller_credit: number | null
    }>(
      `/api/items/${itemId}/refresh`,
      null,
      { params: taskId ? { task_id: taskId } : {} },
    ).then((r) => r.data),
}
