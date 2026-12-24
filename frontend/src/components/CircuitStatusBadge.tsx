/**
 * FR-17 熔断状态徽标（T06865）
 * 15s 轮询熔断快照，读取失败静默降级为「未知」，点击跳转反爬页熔断控制台
 * 页面隐藏或远程限流冷却期内跳过轮询，避免占用有限的远程配额。
 */
import { useEffect, useState } from 'react'
import { Tag, Tooltip } from 'antd'
import { useNavigate } from 'react-router-dom'
import { circuitApi, type CircuitSnapshot } from '../api/circuit'
import { isRateLimitCoolingDown } from '../utils/rateLimit'

const POLL_MS = 15_000

const TAG_BY_STATE: Record<'open' | 'ramp' | 'closed' | 'unknown', { color: string; label: string }> = {
  open: { color: 'red', label: '熔断中' },
  ramp: { color: 'orange', label: '降速中' },
  closed: { color: 'green', label: '正常' },
  unknown: { color: 'default', label: '未知' },
}

export function CircuitStatusBadge() {
  const navigate = useNavigate()
  const [snapshot, setSnapshot] = useState<CircuitSnapshot | null>(null)

  useEffect(() => {
    let cancelled = false
    const tick = () => {
      if (document.hidden || isRateLimitCoolingDown()) return
      circuitApi.getStatus()
        .then((res) => {
          if (!cancelled) setSnapshot(res.circuit)
        })
        .catch(() => {
          if (!cancelled) setSnapshot(null)
        })
    }
    const onVisibility = () => {
      if (!document.hidden) tick()
    }
    tick()
    const timer = globalThis.setInterval(tick, POLL_MS)
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      cancelled = true
      globalThis.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [])

  const state = snapshot?.overall ?? 'unknown'
  const tag = TAG_BY_STATE[state]
  const goConsole = () => navigate('/anticrawl')
  const tip = snapshot
    ? `熔断触发源 ${snapshot.triggered_count} 项 · 点击查看熔断控制台`
    : '熔断状态读取失败，已静默降级为「未知」；点击可前往熔断控制台'

  return (
    <Tooltip title={tip}>
      <Tag
        color={tag.color}
        role="button"
        tabIndex={0}
        aria-label={`熔断状态：${tag.label}`}
        style={{ cursor: 'pointer', userSelect: 'none' }}
        onClick={goConsole}
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            goConsole()
          }
        }}
      >
        {tag.label}
      </Tag>
    </Tooltip>
  )
}
