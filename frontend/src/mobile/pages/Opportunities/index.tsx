/**
 * FR-32 移动端机会卡页（T06800）
 *
 * 单手操作：顶部状态分段 + 纵向卡片流；关键动作与桌面一致
 * （approve / dry_run / ignore 走同一 /api/opportunities/batch 通道）。
 * 推送深链 ?focus=<item_id> 自动滚动并高亮对应机会卡。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Alert, Button, Card, Empty, Segmented, Space, Spin, Tag, Typography, message } from 'antd'
import {
  opportunityApi,
  type OpportunityItem,
  type OpportunitySort,
  type OpportunityStatus,
} from '@/api/opportunity'

const STATUS_TABS: { label: string; value: OpportunityStatus | '' }[] = [
  { label: '全部', value: '' },
  { label: '待处理', value: 'pending' },
  { label: '需复核', value: 'needs_review' },
  { label: '观察中', value: 'observing' },
]

const SORT_TABS: { label: string; value: OpportunitySort }[] = [
  { label: '综合分', value: 'score' },
  { label: '节省额', value: 'saving' },
  { label: '新鲜度', value: 'freshness' },
]

const RISK_COLOR: Record<string, string> = { low: 'green', medium: 'orange', high: 'red' }

export default function MobileOpportunities() {
  const [params] = useSearchParams()
  const focus = params.get('focus') || ''
  const [status, setStatus] = useState<OpportunityStatus | ''>('')
  const [sort, setSort] = useState<OpportunitySort>('score')
  const [items, setItems] = useState<OpportunityItem[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const focusRef = useRef<HTMLDivElement | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await opportunityApi.list({ status, sort, limit: 50 })
      setItems(res.items)
      setTotal(res.total)
    } catch (e) {
      setError(String((e as Error)?.message || e))
    } finally {
      setLoading(false)
    }
  }, [status, sort])

  useEffect(() => {
    void load()
  }, [load])

  // 深链定位：数据加载后滚动到 focus 卡片
  useEffect(() => {
    if (!loading && focus && focusRef.current) {
      focusRef.current.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
  }, [loading, focus, items])

  const act = async (item: OpportunityItem, action: 'approve' | 'dry_run' | 'ignore') => {
    setBusyId(item.item_id)
    try {
      await opportunityApi.batch(action, [item.item_id], { confirm: true })
      let successMessage = '演练已登记'
      if (action === 'approve') successMessage = '已通过审批'
      else if (action === 'ignore') successMessage = '已忽略'
      message.success(successMessage)
      await load()
    } catch (e) {
      message.error(String((e as Error)?.message || e))
    } finally {
      setBusyId(null)
    }
  }

  if (loading) {
    return <div style={{ textAlign: 'center', padding: 48 }}><Spin size="large" /></div>
  }
  if (error) {
    return (
      <Alert type="error" showIcon message="机会队列加载失败" description={error}
        action={<Button size="small" onClick={() => void load()}>重试</Button>} />
    )
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Segmented options={STATUS_TABS} value={status} onChange={(v) => setStatus(v)} block />
      <Segmented options={SORT_TABS} value={sort} onChange={(v) => setSort(v)} block />
      <Typography.Text type="secondary">共 {total} 个机会 · 按{SORT_TABS.find((s) => s.value === sort)?.label}排序</Typography.Text>
      {items.length === 0 && <Empty description="暂无机会卡" />}
      {items.map((item) => (
        <div key={item.item_id} ref={item.item_id === focus ? focusRef : undefined}>
          <Card size="small"
            style={item.item_id === focus ? { outline: '2px solid #FF6200' } : undefined}>
            <div data-testid={`m-opportunity-${item.item_id}`}>
            <Typography.Text strong ellipsis style={{ maxWidth: '100%' }}>{item.title}</Typography.Text>
            <Space size={4} wrap style={{ marginTop: 6 }}>
              <Tag color="blue">分 {item.score.toFixed(1)}</Tag>
              {item.risk_level && <Tag color={RISK_COLOR[item.risk_level] || 'default'}>风险 {item.risk_level}</Tag>}
              <Tag>{item.status_label}</Tag>
            </Space>
            <div style={{ marginTop: 6 }}>
              <Typography.Text delete type="secondary">¥{item.price.toFixed(2)}</Typography.Text>
              {' → '}
              <Typography.Text strong style={{ color: '#d4380d' }}>
                省 ¥{item.estimated_saving.toFixed(2)}
              </Typography.Text>
              {item.target_price != null && (
                <Typography.Text type="secondary"> · 目标价 ¥{item.target_price.toFixed(2)}</Typography.Text>
              )}
            </div>
            <Typography.Paragraph type="secondary" style={{ margin: '4px 0 8px', fontSize: 12 }} ellipsis={{ rows: 2 }}>
              {item.task_name} · {item.status_reason}
            </Typography.Paragraph>
            <Space style={{ width: '100%' }}>
              <Button type="primary" size="large" loading={busyId === item.item_id}
                onClick={() => void act(item, 'approve')}>通过</Button>
              <Button size="large" disabled={busyId === item.item_id}
                onClick={() => void act(item, 'dry_run')}>演练</Button>
              <Button size="large" disabled={busyId === item.item_id}
                onClick={() => void act(item, 'ignore')}>忽略</Button>
            </Space>
            </div>
          </Card>
        </div>
      ))}
    </div>
  )
}
