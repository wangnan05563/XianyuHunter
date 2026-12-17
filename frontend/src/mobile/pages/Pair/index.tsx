/**
 * FR-33 移动端配对页（T06801）
 *
 * 桌面端二维码指向 /xianyu/m/pair?code=XXXX-XXXX：本页自动兑换配对码，
 * 成功后把设备令牌写入 localStorage.xh_token（axios 拦截器随即携带 Bearer），
 * 跳转移动端仪表盘。无 ?code 时提供手动输入。
 * 注意：不套 MobileLayout——配对成功前没有任何可用页面。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useSearchParams, useNavigate } from 'react-router-dom'
import { Alert, Button, Card, Input, Space, Typography } from 'antd'
import { pairingApi } from '@/api/pairing'

/** 配对请求的本地展示状态（T08694）：与任务/订单状态无关，集中定义避免裸写漂移 */
const PAIR_STATUS = {
  IDLE: 'idle',
  SUBMITTING: 'submitting',
  DONE: 'done',
  ERROR: 'error',
} as const
type PairStatus = (typeof PAIR_STATUS)[keyof typeof PAIR_STATUS]

function deviceNameHint(): string {
  const ua = navigator.userAgent
  let brand = '浏览器'
  if (/iPhone|iPad|iPod/i.test(ua)) brand = 'iPhone'
  else if (/Android/i.test(ua)) brand = 'Android'
  else if (/HarmonyOS/i.test(ua)) brand = '鸿蒙'
  return `${brand} 移动端`
}

export default function MobilePair() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const codeFromUrl = params.get('code') || ''
  const [code, setCode] = useState(codeFromUrl)
  const [status, setStatus] = useState<PairStatus>(PAIR_STATUS.IDLE)
  const [error, setError] = useState('')
  const autoTried = useRef(false)

  const submit = useCallback(async (rawCode: string) => {
    const c = rawCode.trim().toUpperCase()
    if (!c) return
    setStatus(PAIR_STATUS.SUBMITTING)
    setError('')
    try {
      // 同源部署：走相对路径；扫码打开的 URL host 即设备可达的后端地址
      const res = await pairingApi.consume({
        code: c, device_name: deviceNameHint(), platform: 'mobile-web',
      })
      if (!res?.token) throw new Error(res ? '服务端未返回令牌' : '配对请求失败')
      localStorage.setItem('xh_token', res.token)
      setStatus(PAIR_STATUS.DONE)
      setTimeout(() => navigate('/m/', { replace: true }), 800)
    } catch (e) {
      setStatus(PAIR_STATUS.ERROR)
      const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail
      setError(detail || String((e as Error)?.message || e))
    }
  }, [navigate])

  // 扫码直达：URL 带 code 时自动兑换一次
  useEffect(() => {
    if (codeFromUrl && !autoTried.current) {
      autoTried.current = true
      void submit(codeFromUrl)
    }
  }, [codeFromUrl, submit])

  return (
    <div style={{ padding: 16, maxWidth: 480, margin: '0 auto' }}>
      <Card title="连接桌面端" data-testid="m-pair-card">
        <Space direction="vertical" style={{ width: '100%' }} size={12}>
          <Typography.Text type="secondary">
            输入桌面端显示的 8 位配对码（一次性、5 分钟内有效），或在桌面端扫码页直接扫码进入本页。
          </Typography.Text>
          <Input
            size="large"
            maxLength={9}
            placeholder="XXXX-XXXX"
            value={code}
            onChange={(e) => setCode(e.target.value)}
            data-testid="m-pair-code"
            autoComplete="off"
          />
          <Button type="primary" size="large" block loading={status === PAIR_STATUS.SUBMITTING}
            disabled={!code.trim()} data-testid="m-pair-submit"
            onClick={() => void submit(code)}>
            配对连接
          </Button>
          {status === PAIR_STATUS.DONE && (
            <Alert type="success" showIcon message="配对成功，正在进入仪表盘…" />
          )}
          {status === PAIR_STATUS.ERROR && (
            <Alert type="error" showIcon message="配对失败" description={error} />
          )}
        </Space>
      </Card>
    </div>
  )
}

