/**
 * FR-32 移动端账号告警页（T06800）
 *
 * 数据源与桌面 AccountMatrix 相同（/api/auth/accounts/matrix）：
 * 每账号一张状态卡（登录态/Cookie 新鲜度/健康分/风险标签），
 * 异常账号（expired/disabled/健康分低/Cookie 过期）置顶并标红，
 * 供单手快速定位需要处理的账号。
 */
import { useCallback, useEffect, useState, type CSSProperties } from 'react'
import { Alert, Button, Card, Space, Statistic, Tag, Typography } from 'antd'
import { authApi, type AccountMatrixResult, type AccountMatrixRow } from '@/api/auth'

const STATUS_META: Record<AccountMatrixRow['status'], { color: string; label: string }> = {
  active: { color: 'green', label: '正常' },
  expired: { color: 'red', label: '已过期' },
  disabled: { color: 'default', label: '已禁用' },
}

function alertLevel(row: AccountMatrixRow): 'ok' | 'warn' | 'bad' {
  if (row.status !== 'active' || row.health.score < 40) return 'bad'
  if (!row.online || row.cookie.expired_count > 0 || row.health.score < 70 || row.risk_tags.length) return 'warn'
  return 'ok'
}

const LEVEL_STYLE: Record<string, CSSProperties> = {
  ok: {},
  warn: { borderLeft: '3px solid #faad14' },
  bad: { borderLeft: '3px solid #ff4d4f' },
}

function healthColor(score: number): string {
  if (score >= 70) return 'green'
  if (score >= 40) return 'orange'
  return 'red'
}

export default function MobileAccounts() {
  const [data, setData] = useState<AccountMatrixResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      setData(await authApi.getAccountMatrix())
    } catch (e) {
      setError(String((e as Error)?.message || e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  if (error) {
    return <Alert type="error" showIcon message="账号矩阵加载失败" description={error}
      action={<Button size="small" onClick={() => void load()}>重试</Button>} />
  }
  if (loading || !data) {
    return <div style={{ textAlign: 'center', padding: 48 }}><Typography.Text type="secondary">加载中…</Typography.Text></div>
  }

  const rows = [...data.accounts].sort((a, b) => {
    const rank = { bad: 0, warn: 1, ok: 2 } as const
    return rank[alertLevel(a)] - rank[alertLevel(b)]
  })

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Card size="small" data-testid="m-accounts-summary">
        <Space size="large" wrap>
          <Statistic title="总数" value={data.summary.total} />
          <Statistic title="在线" value={data.summary.online} />
          <Statistic title="过期" value={data.summary.expired}
            valueStyle={data.summary.expired ? { color: '#ff4d4f' } : undefined} />
          <Statistic title="可运行" value={data.summary.runnable} />
        </Space>
      </Card>
      {rows.map((row) => {
        const meta = STATUS_META[row.status]
        const level = alertLevel(row)
        return (
          <Card key={row.user_id} size="small" style={LEVEL_STYLE[level]}
            data-testid={`m-account-${row.user_id}`}>
            <Space size={4} wrap>
              <Typography.Text strong>{row.custom_alias || row.nickname || row.user_id}</Typography.Text>
              <Tag color={meta.color}>{meta.label}</Tag>
              <Tag color={row.online ? 'blue' : 'default'}>{row.online ? '在线' : '离线'}</Tag>
              {row.is_current && <Tag color="purple">当前</Tag>}
            </Space>
            <div style={{ marginTop: 6 }}>
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                Cookie {row.cookie.count} 个
                {row.cookie.age_days == null ? '' : ` · ${row.cookie.age_days} 天前更新`}
                {row.cookie.expired_count > 0 ? ` · ${row.cookie.expired_count} 个已过期` : ''}
              </Typography.Text>
            </div>
            <Space size={4} wrap style={{ marginTop: 6 }}>
              <Tag color={healthColor(row.health.score)}>
                健康 {row.health.score}
              </Tag>
              {row.risk_tags.map((t) => <Tag key={t} color="volcano">{t}</Tag>)}
            </Space>
            {row.health.reasons.length > 0 && (
              <Typography.Paragraph type="secondary" style={{ margin: '6px 0 0', fontSize: 12 }} ellipsis={{ rows: 2 }}>
                {row.health.reasons.map((r) => r.label).join('；')}
              </Typography.Paragraph>
            )}
            <Typography.Paragraph type="secondary" style={{ margin: '4px 0 0', fontSize: 12 }}>
              绑定任务 {row.bound_tasks.length} 个
              {row.last_success_at ? ` · 最近成功 ${new Date(row.last_success_at).toLocaleString()}` : ' · 尚无成功记录'}
            </Typography.Paragraph>
          </Card>
        )
      })}
    </div>
  )
}
