/**
 * FR-32 移动端审批中心（T06800）
 *
 * 与桌面 Inbox 同源数据（/api/v3/inbox），默认过滤审批类；
 * 动作按钮复用卡片下发的 actions 声明，危险动作两段式确认
 * （先不带 confirm 预调，收到 confirmation_required 后携 token 二次提交），
 * 与桌面口径一致。
 */
import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Empty, Modal, Segmented, Space, Spin, Tag, Typography, message } from 'antd'
import {
  inboxApi,
  type InboxAction,
  type InboxItem,
  type InboxType,
} from '@/api/inbox'

const TYPE_TABS: { label: string; value: InboxType | '' }[] = [
  { label: '审批', value: 'approval' },
  { label: '降价', value: 'price' },
  { label: '账号', value: 'account' },
  { label: '执行', value: 'execution' },
  { label: '全部', value: '' },
]

const PRIORITY_COLOR: Record<string, string> = {
  critical: 'red', attention: 'orange', normal: 'blue', digest: 'default',
}

export default function MobileInbox() {
  const [type, setType] = useState<InboxType | ''>('approval')
  const [items, setItems] = useState<InboxItem[]>([])
  const [unread, setUnread] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await inboxApi.list({ types: type ? [type] : [], limit: 50 })
      setItems(res.items)
      setUnread(res.counts.unread)
    } catch (e) {
      setError(String((e as Error)?.message || e))
    } finally {
      setLoading(false)
    }
  }, [type])

  useEffect(() => {
    void load()
  }, [load])

  const runAction = async (item: InboxItem, action: InboxAction) => {
    if (action.danger) {
      const ok = await new Promise<boolean>((resolve) => {
        Modal.confirm({
          title: `${action.label}？`,
          content: item.title,
          okText: '确认执行',
          cancelText: '取消',
          onOk: () => resolve(true),
          onCancel: () => resolve(false),
        })
      })
      if (!ok) return
    }
    setBusy(item.id)
    try {
      let res = await inboxApi.act(item.id, { action: action.action, confirm: false })
      if (res.status === 'confirmation_required' && res.confirmation_token) {
        res = await inboxApi.act(item.id, {
          action: action.action, confirm: true, confirmation_token: res.confirmation_token,
        })
      }
      if (res.ok) {
        message.success(res.status_label || res.message || '已处理')
      } else if (res.status !== 'success') {
        message.warning(res.message || `操作状态：${res.status}`)
      }
      await load()
    } catch (e) {
      message.error(String((e as Error)?.message || e))
    } finally {
      setBusy(null)
    }
  }

  const openItem = async (item: InboxItem) => {
    if (item.unread) {
      try {
        await inboxApi.markRead(item.id)
        setItems((prev) => prev.map((p) => (p.id === item.id ? { ...p, unread: false } : p)))
        setUnread((n) => Math.max(0, n - 1))
      } catch {
        // 阅读标记失败不阻塞查看
      }
    }
    if (item.deep_link) {
      // 桌面站内深链切到对应 /m 路由，保留 query（如 ?focus=item_id）
      const [path, query] = item.deep_link.split('?')
      const seg = path.replace(/^\//, '').split('/')[0] || 'inbox'
      const basePath = globalThis.location.pathname.split('/m/')[0]
      const querySuffix = query ? `?${query}` : ''
      globalThis.location.assign(`${basePath}/m/${seg}/${querySuffix}`)
    }
  }

  if (loading) {
    return <div style={{ textAlign: 'center', padding: 48 }}><Spin size="large" /></div>
  }
  if (error) {
    return <Alert type="error" showIcon message="收件箱加载失败" description={error}
      action={<Button size="small" onClick={() => void load()}>重试</Button>} />
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <Segmented options={TYPE_TABS} value={type} onChange={(v) => setType(v)} block />
      <Typography.Text type="secondary" data-testid="m-inbox-summary">
        未读 {unread} · 共 {items.length} 条
      </Typography.Text>
      {items.length === 0 && <Empty description="收件箱已清空" />}
      {items.map((item) => (
        <Card key={item.id} size="small" onClick={() => void openItem(item)}
          data-testid={`m-inbox-${item.type}`}
          style={item.unread ? { borderLeft: '3px solid #FF6200' } : undefined}>
          <Space size={4} wrap>
            <Tag color={PRIORITY_COLOR[item.priority] || 'default'}>{item.priority_label}</Tag>
            <Tag>{item.type_label}</Tag>
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>{item.source_label}</Typography.Text>
          </Space>
          <Typography.Paragraph strong style={{ margin: '6px 0' }} ellipsis={{ rows: 2 }}>
            {item.title}
          </Typography.Paragraph>
          <Typography.Paragraph type="secondary" style={{ fontSize: 12 }} ellipsis={{ rows: 3 }}>
            {item.body}
          </Typography.Paragraph>
          {(item.actions || []).some((a) => a.action !== 'view') && (
            <Space wrap style={{ marginTop: 4 }}>
              {(item.actions || [])
                .filter((a) => a.action !== 'view' && a.enabled)
                .map((a) => (
                  <Button key={a.action} size="large" type={a.action === 'approve' ? 'primary' : 'default'}
                    danger={a.danger} loading={busy === item.id}
                    onClick={(ev) => {
                      ev.stopPropagation()
                      void runAction(item, a)
                    }}>
                    {a.label}
                  </Button>
                ))}
            </Space>
          )}
        </Card>
      ))}
    </div>
  )
}
