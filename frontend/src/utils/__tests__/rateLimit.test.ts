import { afterEach, describe, expect, it } from 'vitest'
import {
  DEFAULT_RATE_LIMIT_COOLDOWN_MS,
  MAX_RATE_LIMIT_COOLDOWN_MS,
  getRateLimitCooldownRemainingMs,
  isRateLimitCoolingDown,
  nextSseReconnectDelay,
  noteRateLimit,
  parseRetryAfterMs,
  resetRateLimitCooldown,
} from '../rateLimit'

afterEach(() => {
  resetRateLimitCooldown()
})

describe('parseRetryAfterMs', () => {
  it('解析秒数并夹在 1s~120s 之间', () => {
    expect(parseRetryAfterMs('12')).toBe(12_000)
    expect(parseRetryAfterMs('0.2')).toBe(1_000)
    expect(parseRetryAfterMs('999')).toBe(MAX_RATE_LIMIT_COOLDOWN_MS)
    expect(parseRetryAfterMs(5)).toBe(5_000)
  })

  it('支持 HTTP 日期格式；缺失或非法时回退默认值', () => {
    const now = Date.parse('2026-12-24T00:00:00Z')
    expect(parseRetryAfterMs('Thu, 24 Dec 2026 00:00:20 GMT', now)).toBe(20_000)
    expect(parseRetryAfterMs(undefined, now)).toBe(DEFAULT_RATE_LIMIT_COOLDOWN_MS)
    expect(parseRetryAfterMs('not-a-date', now)).toBe(DEFAULT_RATE_LIMIT_COOLDOWN_MS)
  })
})

describe('rate limit cooldown', () => {
  it('noteRateLimit 记录冷却窗口，期间 isRateLimitCoolingDown 为 true，过期后恢复', () => {
    const now = 1_000_000
    expect(isRateLimitCoolingDown(now)).toBe(false)
    noteRateLimit('30', now)
    expect(isRateLimitCoolingDown(now + 29_999)).toBe(true)
    expect(getRateLimitCooldownRemainingMs(now + 10_000)).toBe(20_000)
    expect(isRateLimitCoolingDown(now + 30_000)).toBe(false)
  })

  it('较短的 Retry-After 不会缩短已有冷却窗口', () => {
    const now = 1_000_000
    noteRateLimit('60', now)
    noteRateLimit('5', now + 1_000)
    expect(getRateLimitCooldownRemainingMs(now + 1_000)).toBe(59_000)
  })
})

describe('nextSseReconnectDelay', () => {
  it('按 3s 起指数退避并封顶 60s，带 ±20% 抖动', () => {
    expect(nextSseReconnectDelay(0, () => 0.5)).toBe(3_000)
    expect(nextSseReconnectDelay(1, () => 0.5)).toBe(6_000)
    expect(nextSseReconnectDelay(2, () => 0.5)).toBe(12_000)
    expect(nextSseReconnectDelay(3, () => 0.5)).toBe(24_000)
    expect(nextSseReconnectDelay(4, () => 0.5)).toBe(48_000)
    expect(nextSseReconnectDelay(5, () => 0.5)).toBe(60_000)
    expect(nextSseReconnectDelay(9, () => 0.5)).toBe(60_000)
    expect(nextSseReconnectDelay(0, () => 0)).toBe(2_400)
    expect(nextSseReconnectDelay(0, () => 1)).toBe(3_600)
  })
})