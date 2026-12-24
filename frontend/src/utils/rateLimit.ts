/**
 * 远程限流（HTTP 429）冷却协调。
 *
 * 为什么需要全局冷却：
 * - 后端 RemoteGuardMiddleware 按来源 IP 做 60s 滑动窗口，一旦超限，继续按原频率轮询
 *   只会持续撞 429，窗口永远腾不出空位；
 * - 所有 axios 请求共用该状态：任一接口收到 429 并带 Retry-After 后，各轮询器在冷却期内主动跳过，
 *   等窗口恢复再继续，避免“越限流越重试”的雪崩。
 */

export const DEFAULT_RATE_LIMIT_COOLDOWN_MS = 15_000
export const MAX_RATE_LIMIT_COOLDOWN_MS = 120_000

let cooldownUntil = 0

function clampCooldown(ms: number): number {
  if (!Number.isFinite(ms) || ms <= 0) return DEFAULT_RATE_LIMIT_COOLDOWN_MS
  return Math.min(Math.max(ms, 1_000), MAX_RATE_LIMIT_COOLDOWN_MS)
}

/** 解析 Retry-After（秒数或 HTTP 日期）；无法解析时返回默认冷却时长。 */
export function parseRetryAfterMs(value: unknown, now = Date.now()): number {
  const raw = Array.isArray(value) ? value[0] : value
  const text = String(raw ?? '').trim()
  if (!text) return DEFAULT_RATE_LIMIT_COOLDOWN_MS
  const seconds = Number(text)
  if (Number.isFinite(seconds)) return clampCooldown(seconds * 1000)
  const dateMs = Date.parse(text)
  if (Number.isFinite(dateMs)) return clampCooldown(dateMs - now)
  return DEFAULT_RATE_LIMIT_COOLDOWN_MS
}

/** 记录一次 429：取 Retry-After 与已有冷却的较大值，避免短冷却覆盖长冷却。 */
export function noteRateLimit(retryAfter: unknown, now = Date.now()): number {
  const until = now + parseRetryAfterMs(retryAfter, now)
  cooldownUntil = Math.max(cooldownUntil, until)
  return cooldownUntil
}

export function isRateLimitCoolingDown(now = Date.now()): boolean {
  return now < cooldownUntil
}

export function getRateLimitCooldownRemainingMs(now = Date.now()): number {
  return Math.max(0, cooldownUntil - now)
}

/** 仅供测试与登出/重连场景重置状态。 */
export function resetRateLimitCooldown(): void {
  cooldownUntil = 0
}

/**
 * SSE 重连退避（EventSource 拿不到 429 的 Retry-After，只能按失败次数指数退避）：
 * 3s → 6s → 12s → 24s → 48s → 60s 封顶，并叠加 ±20% 抖动防止多标签页同时重连。
 */
export function nextSseReconnectDelay(attempt: number, random = Math.random): number {
  const safeAttempt = Math.max(0, Math.floor(attempt))
  const base = Math.min(60_000, 3_000 * 2 ** Math.min(safeAttempt, 5))
  const jitter = 0.8 + random() * 0.4
  return Math.round(base * jitter)
}