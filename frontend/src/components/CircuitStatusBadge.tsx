/**
 * FR-17 熔断状态徽标（T06865）
 * 5s 轮询熔断快照，读取失败静默降级为「未知」，点击跳转反爬页熔断控制台
 */
import { useEffect, useState } from 'react'
import { Tag, Tooltip } from 'antd'
import { useNavigate } from 'react-router-dom'
import { circuitApi, type CircuitSnapshot } from '../api/circuit'

const POLL_MS = 5000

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
      circuitApi.getStatus()
        .then((res) => {
          if (!cancelled) setSnapshot(res.circuit)
        })
        .catch(() => {
          if (!cancelled) setSnapshot(null)
        })
    }
    tick()
    const timer = globalThis.setInterval(tick, POLL_MS)
    return () => {
      cancelled = true
      globalThis.clearInterval(timer)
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
