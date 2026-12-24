// FR-05 全局暂停状态上下文
//
// 为什么用 Provider 而不是每个页面各自请求：
// - 顶栏、账号页、任务页必须看到同一份状态，否则切换路由后 badge 会短暂不一致；
// - 30 秒轮询一次即可，暂停不是高频操作，没必要 SSE/WebSocket；
// - 页面隐藏或远程限流冷却期内跳过轮询，避免占用有限的远程配额；
// - 面板写成功后直接把响应里的 risk 状态回写上下文，所有消费方立即更新，
//   不必等下一次轮询。

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { riskApi } from '../api'
import type { RiskPauseChange, RiskPauseResponse, RiskStatus } from '../api/risk'
import { isRateLimitCoolingDown } from '../utils/rateLimit'

interface GlobalPauseContextValue {
  status: RiskStatus | null
  loading: boolean
  error: string | null
  refresh: () => Promise<void>
  applyChanges: (
    changes: RiskPauseChange[],
    reason: string,
    confirm?: boolean,
  ) => Promise<RiskPauseResponse>
}

const EMPTY_CONTEXT: GlobalPauseContextValue = {
  status: null,
  loading: false,
  error: null,
  refresh: async () => undefined,
  applyChanges: async () => {
    throw new Error('GlobalPauseProvider 未挂载')
  },
}

const GlobalPauseContext = createContext<GlobalPauseContextValue>(EMPTY_CONTEXT)

export function GlobalPauseProvider({
  children,
  pollMs = 30_000,
}: {
  readonly children: ReactNode
  readonly pollMs?: number
}) {
  const [status, setStatus] = useState<RiskStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)

  const refresh = useCallback(async () => {
    try {
      const data = await riskApi.getStatus()
      setStatus(data.risk)
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : '全局暂停状态读取失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
    const tick = () => {
      if (document.hidden || isRateLimitCoolingDown()) return
      void refresh()
    }
    const timer = globalThis.setInterval(tick, Math.max(5_000, pollMs))
    const onVisibility = () => { if (!document.hidden) tick() }
    document.addEventListener('visibilitychange', onVisibility)
    return () => {
      globalThis.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisibility)
    }
  }, [pollMs, refresh])

  const applyChanges = useCallback(
    async (changes: RiskPauseChange[], reason: string, confirm = false) => {
      const result = await riskApi.pause(changes, reason, confirm)
      // confirmation_required 时后端也返回当前 risk，回写可保证弹窗背后状态是最新的。
      if (result.risk) setStatus(result.risk)
      setError(null)
      return result
    },
    [],
  )

  const value = useMemo(
    () => ({ status, loading, error, refresh, applyChanges }),
    [status, loading, error, refresh, applyChanges],
  )

  return (
    <GlobalPauseContext.Provider value={value}>
      {children}
    </GlobalPauseContext.Provider>
  )
}

export function useGlobalPause(): GlobalPauseContextValue {
  return useContext(GlobalPauseContext)
}

/** 供纯函数/测试复用：把三通道状态压成一句用户文案。 */
export function describePausedScopes(status: RiskStatus | null): string {
  if (!status?.paused_scopes?.length) return '全局运行正常'
  const labels = status.scopes
    .filter((item) => item.paused)
    .map((item) => item.label)
    .join('、')
  return labels ? `全局已暂停：${labels}` : status.summary
}
