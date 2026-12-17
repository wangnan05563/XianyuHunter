import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { App as AntdApp, Card, Empty, Segmented, Select, Spin, Tag } from 'antd'
import {
  BellOutlined,
  CheckOutlined,
  ReloadOutlined,
  ThunderboltOutlined,
  ClockCircleOutlined,
  SafetyCertificateOutlined,
  DollarOutlined,
  CheckCircleOutlined,
  BarChartOutlined,
  InboxOutlined,
  HistoryOutlined,
} from '@ant-design/icons'
import ReplayDrawer from '../../components/ReplayDrawer'
import { formatDateTime } from '../../utils/timeFormat'
import {
  inboxApi,
  type InboxAction,
  type InboxActResponse,
  type InboxItem,
  type InboxListResponse,
  type InboxPriority,
  type InboxReadFilter,
  type InboxType,
} from '../../api'
import './inbox.css'

const TYPE_OPTIONS: { value: InboxType | 'all'; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'approval', label: '待审批' },
  { value: 'price', label: '价格' },
  { value: 'account', label: '账号' },
  { value: 'execution', label: '执行' },
  { value: 'weekly', label: '周报' },
]

const TYPE_ICON: Record<InboxType, ReactNode> = {
  approval: <ThunderboltOutlined />,
  price: <DollarOutlined />,
  account: <SafetyCertificateOutlined />,
  execution: <CheckCircleOutlined />,
  weekly: <BarChartOutlined />,
}

const TYPE_TONE: Record<InboxType, string> = {
  approval: 'amber',
  price: 'blue',
  account: 'red',
  execution: 'green',
  weekly: 'violet',
}

function parseType(value: string | null): InboxType | 'all' {
  if (!value) return 'all'
  return TYPE_OPTIONS.some((item) => item.value === value) ? (value as InboxType) : 'all'
}

function parseRead(value: string | null): InboxReadFilter | undefined {
  return value === 'unread' || value === 'read' ? value : undefined
}

function minutesLabel(minutes?: number | null): string {
  if (minutes == null) return '—'
  if (minutes < 60) return `${minutes} 分`
  if (minutes < 1440) return `${Math.floor(minutes / 60)} 小时`
  return `${Math.floor(minutes / 1440)} 天`
}

function newRequestId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID().replaceAll('-', '')
  }
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`
}

function actionButtonClass(action: InboxAction): string {
  const classes = ['inbox-action-button']
  if (action.danger) classes.push('is-danger')
  else if (action.action === 'approve' || action.action === 'self_heal') classes.push('is-primary')
  return classes.join(' ')
}

function markItemRead(item: InboxItem, id: string): InboxItem {
  return item.id === id ? { ...item, unread: false, read_at: new Date().toISOString() } : item
}

type InboxGroup = InboxListResponse['groups'][number]

function markGroupItemRead(group: InboxGroup, id: string): InboxGroup {
  const groupItems = group.items.map((item) => markItemRead(item, id))
  return { ...group, items: groupItems, unread: groupItems.filter((item) => item.unread).length }
}

function ItemActionButtons({ item, acting, onAct, onReplay }: {
  readonly item: InboxItem
  readonly acting: string | null
  readonly onAct: (item: InboxItem, action: InboxAction) => void
  readonly onReplay: (taskId: string) => void
}) {
  const actions = item.actions ?? []
  const replayTaskId = item.ref_type === 'task' ? item.ref_id : undefined
  if (actions.length === 0 && !replayTaskId) return null
  return (
    <div className="inbox-row-actions" aria-label={`${item.title} 可执行动作`}>
      {actions.map((action) => (
        <button
          key={action.action}
          type="button"
          className={actionButtonClass(action)}
          title={action.enabled ? undefined : (action.disabled_reason ?? undefined)}
          disabled={!action.enabled || acting === `${item.id}:${action.action}`}
          onClick={() => onAct(item, action)}
        >
          {acting === `${item.id}:${action.action}` ? '处理中…' : action.label}
        </button>
      ))}
      {replayTaskId ? (
        <button
          type="button"
          className="inbox-action-button"
          title="查看该任务最近一轮执行回放"
          onClick={() => onReplay(replayTaskId)}
        >
          <HistoryOutlined /> 回放
        </button>
      ) : null}
    </div>
  )
}

export default function InboxPage() {
  const { message, modal } = AntdApp.useApp()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const [data, setData] = useState<InboxListResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [actionLoading, setActionLoading] = useState(false)
  const [acting, setActing] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  // FR-13（T06791）：行动项引用任务时可直接打开该任务的执行回放抽屉
  const [replayTask, setReplayTask] = useState<string | null>(null)

  const typeFilter = parseType(searchParams.get('type'))
  const readFilter = parseRead(searchParams.get('read'))
  const priorityFilter = searchParams.get('priority') as InboxPriority | null

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await inboxApi.list({
        types: typeFilter === 'all' ? undefined : [typeFilter],
        read: readFilter,
        priority: priorityFilter || undefined,
        limit: 100,
      })
      setData(res)
    } catch (e) {
      setError(e instanceof Error ? e.message : '行动中心加载失败')
    } finally {
      setLoading(false)
    }
  }, [typeFilter, readFilter, priorityFilter])

  useEffect(() => { void load() }, [load])

  const updateFilter = (key: 'type' | 'read' | 'priority', value?: string) => {
    const next = new URLSearchParams(searchParams)
    if (value) next.set(key, value)
    else next.delete(key)
    setSearchParams(next, { replace: true })
  }

  const markReadLocally = (id: string) => {
    setData((prev) => {
      if (!prev) return prev
      const items = prev.items.map((item) => markItemRead(item, id))
      const groups = prev.groups.map((group) => markGroupItemRead(group, id))
      return {
        ...prev,
        items,
        groups,
        counts: {
          ...prev.counts,
          unread: Math.max(0, prev.counts.unread - 1),
        },
        summary: {
          ...prev.summary,
          pending: Math.max(0, prev.summary.pending - 1),
          processed_today: prev.summary.processed_today + 1,
        },
      }
    })
  }

  const openItem = async (item: InboxItem) => {
    if (item.unread) {
      markReadLocally(item.id)
      try {
        await inboxApi.markRead(item.id)
      } catch {
        message.warning('已打开，但标记已读失败；下次刷新会恢复为未读')
      }
    }
    if (item.deep_link && item.deep_link.startsWith('/') && item.deep_link !== '/inbox') {
      navigate(item.deep_link)
    }
  }

  const markAllRead = async () => {
    if (!data || data.counts.unread === 0) {
      message.info('当前没有未读通知')
      return
    }
    setActionLoading(true)
    try {
      const res = await inboxApi.markAllRead()
      message.success(`已标记 ${res.updated} 条为已读`)
      await load()
    } catch {
      message.error('全部标记已读失败')
    } finally {
      setActionLoading(false)
    }
  }

  const handleActResult = async (item: InboxItem, action: InboxAction, res: InboxActResponse) => {
    if (res.status === 'confirmation_required') {
      message.info(res.message || '请完成确认后再执行')
      return
    }
    if (res.ok) {
      message.success(`${action.label}：${res.message}`)
      if (action.action === 'view' || action.action === 'adjust_alert') {
        const link = res.result && typeof res.result.deep_link === 'string'
          ? res.result.deep_link
          : item.deep_link
        if (link && link.startsWith('/') && link !== '/inbox') navigate(link)
      }
      await load()
      return
    }
    const trace = res.trace_id ? `（审计 ${res.trace_id}）` : ''
    message.error(`${action.label}失败：${res.message}${trace}`)
  }

  const executeAct = async (
    item: InboxItem,
    action: InboxAction,
    options: { requestId: string; token?: string | null },
  ) => {
    const key = `${item.id}:${action.action}`
    setActing(key)
    try {
      const res = await inboxApi.act(item.id, {
        action: action.action,
        confirm: action.requires_confirmation,
        confirmation_token: options.token ?? undefined,
        request_id: options.requestId,
      })
      await handleActResult(item, action, res)
    } catch (e) {
      message.error(e instanceof Error ? e.message : `${action.label}失败`)
    } finally {
      setActing(null)
    }
  }

  const openConfirm = (
    item: InboxItem,
    action: InboxAction,
    options: { requestId: string; token?: string | null },
  ) => {
    modal.confirm({
      title: `${action.label}：${item.title}`,
      width: 480,
      okText: '确认执行',
      cancelText: '取消',
      okButtonProps: action.danger ? { danger: true } : undefined,
      content: (
        <div className="inbox-confirm">
          <p>{item.body}</p>
          {action.danger ? (
            <div className="inbox-confirm-danger">
              危险动作：将进入真实执行或重启链路，可能产生订单或影响正在运行的任务。请核对价格、账号与任务状态；本次已生成一次性二次确认令牌。
            </div>
          ) : (
            <div className="inbox-confirm-note">动作会写入审计记录；失败时通知会保留。</div>
          )}
        </div>
      ),
      onOk: async () => {
        await executeAct(item, action, options)
      },
    })
  }

  const requestAct = async (item: InboxItem, action: InboxAction) => {
    if (!action.enabled) {
      message.warning(action.disabled_reason || '当前动作不可用')
      return
    }
    const requestId = newRequestId()
    if (action.confirmation === 'none') {
      await executeAct(item, action, { requestId })
      return
    }
    if (action.confirmation === 'double') {
      const key = `${item.id}:${action.action}`
      setActing(key)
      try {
        const pre = await inboxApi.act(item.id, {
          action: action.action,
          confirm: false,
          request_id: requestId,
        })
        if (pre.status !== 'confirmation_required' || !pre.confirmation_token) {
          await handleActResult(item, action, pre)
          return
        }
        openConfirm(item, action, { requestId, token: pre.confirmation_token })
      } catch (e) {
        message.error(e instanceof Error ? e.message : `${action.label}确认失败`)
      } finally {
        setActing(null)
      }
      return
    }
    openConfirm(item, action, { requestId })
  }

  const handleRowAction = (target: InboxItem, action: InboxAction) => {
    void requestAct(target, action)
  }

  const typeOptions = useMemo(() => (
    TYPE_OPTIONS.map((option) => ({
      ...option,
      count: option.value === 'all'
        ? (data?.counts.total ?? 0)
        : (data?.types.find((item) => item.value === option.value)?.count ?? 0),
    }))
  ), [data])

  const selectedTypeLabel = typeOptions.find((option) => option.value === typeFilter)?.label ?? '全部'
  const isEmpty = !loading && (data?.groups.length ?? 0) === 0

  let panelBody: ReactNode
  if (error) {
    panelBody = (
            <div className="inbox-error">
              <span>{error}</span>
              <button type="button" className="inbox-text-button" onClick={() => void load()}>重试</button>
            </div>
    )
  } else if (isEmpty) {
    panelBody = (
            <Empty
              className="inbox-empty"
              description={typeFilter === 'all' && !readFilter
                ? '暂无需要处理的通知'
                : `当前筛选「${selectedTypeLabel}」下没有通知`}
            />
    )
  } else {
    panelBody = (
            <div className="inbox-groups">
              {(data?.groups ?? []).map((group) => (
                <section className="inbox-group" key={group.priority} aria-labelledby={`inbox-group-${group.priority}`}>
                  <div className="inbox-group-head">
                    <span id={`inbox-group-${group.priority}`} className={`inbox-group-label is-${group.priority}`}>
                      {group.priority_label}
                    </span>
                    <span className="inbox-group-count">{group.unread} 未读 / {group.total}</span>
                  </div>
                  <ul className="inbox-list">
                    {group.items.map((item) => (
                      <li key={item.id}>
                        <div className={`inbox-row-shell${item.unread ? ' is-unread' : ''}`}>
                          <button
                            type="button"
                            className="inbox-row"
                            onClick={() => void openItem(item)}
                            aria-label={`${item.unread ? '未读：' : ''}${item.title}`}
                          >
                            <span className={`inbox-row-icon is-${TYPE_TONE[item.type]}`}>
                              {TYPE_ICON[item.type]}
                            </span>
                            <span className="inbox-row-main">
                              <span className="inbox-row-kicker">
                                {item.unread ? <span className="inbox-unread-dot" aria-hidden="true" /> : null}
                                {item.priority_label} · {item.type_label}
                                <span className="inbox-source">{item.source_label}</span>
                              </span>
                              <strong className="inbox-row-title">{item.title}</strong>
                              <span className="inbox-row-body">{item.body}</span>
                              <span className="inbox-row-meta">
                                <span>{formatDateTime(item.created_at)}</span>
                                {item.age_minutes == null ? null : <span>· {minutesLabel(item.age_minutes)}前</span>}
                              </span>
                            </span>
                            <span className="inbox-row-trailing">
                              {item.read_at ? <Tag bordered={false}>已读</Tag> : <Tag color="red" bordered={false}>未读</Tag>}
                              {item.deep_link ? <span className="inbox-deep-link">查看 →</span> : null}
                            </span>
                          </button>
                          <ItemActionButtons item={item} acting={acting} onAct={handleRowAction} onReplay={setReplayTask} />
                        </div>
                      </li>
                    ))}
                  </ul>
                </section>
              ))}
            </div>
    )
  }

  return (
    <div className="page-container inbox-page" data-testid="inbox-page">
      <header className="inbox-header">
        <div>
          <div className="inbox-eyebrow"><InboxOutlined /> 行动中心 / 只处理需要你的事</div>
          <h1 className="inbox-title">统一收件箱</h1>
          <p className="inbox-subtitle">价格、账号、执行、审批、系统周报统一收口；每条通知都能直接变成动作，动作后进审计。</p>
        </div>
        <div className="inbox-header-actions">
          <button type="button" className="inbox-text-button" onClick={() => void load()} disabled={loading}>
            <ReloadOutlined /> 刷新
          </button>
          <button
            type="button"
            className="inbox-primary-button"
            onClick={() => void markAllRead()}
            disabled={actionLoading || (data?.counts.unread ?? 0) === 0}
          >
            <CheckOutlined /> 全部已读
          </button>
        </div>
      </header>

      <div className="inbox-summary" aria-label="收件箱摘要">
        <div className="inbox-summary-item">
          <span className="inbox-summary-icon amber"><BellOutlined /></span>
          <div><strong>{data?.summary.pending ?? 0}</strong><span>待处理</span></div>
        </div>
        <div className="inbox-summary-item">
          <span className="inbox-summary-icon green"><CheckCircleOutlined /></span>
          <div><strong>{data?.summary.processed_today ?? 0}</strong><span>今日已处理</span></div>
        </div>
        <div className="inbox-summary-item">
          <span className="inbox-summary-icon blue"><ClockCircleOutlined /></span>
          <div><strong>{minutesLabel(data?.summary.avg_response_minutes)}</strong><span>平均响应</span></div>
        </div>
        <div className="inbox-summary-item">
          <span className="inbox-summary-icon violet"><BarChartOutlined /></span>
          <div><strong>{data ? `${data.summary.weekly_rate}%` : '—'}</strong><span>本周处理率</span></div>
        </div>
      </div>

      <Card className="inbox-panel" styles={{ body: { padding: 0 } }}>
        <div className="inbox-panel-head">
          <div className="inbox-tabs" role="tablist" aria-label="通知类型筛选">
            {typeOptions.map((option) => (
              <button
                key={option.value}
                type="button"
                role="tab"
                aria-selected={typeFilter === option.value}
                className={`inbox-chip${typeFilter === option.value ? ' is-active' : ''}`}
                onClick={() => updateFilter('type', option.value === 'all' ? undefined : option.value)}
              >
                {option.label} <span>{option.count}</span>
              </button>
            ))}
          </div>
          <div className="inbox-panel-filters">
            <Segmented
              size="small"
              value={readFilter ?? 'all'}
              options={[
                { label: '全部', value: 'all' },
                { label: '未读', value: 'unread' },
                { label: '已读', value: 'read' },
              ]}
              onChange={(value) => updateFilter('read', value === 'all' ? undefined : String(value))}
            />
            <Select
              size="small"
              allowClear
              placeholder="优先级"
              value={priorityFilter ?? undefined}
              style={{ width: 108 }}
              options={[
                { value: 'critical', label: '紧急' },
                { value: 'attention', label: '待处理' },
                { value: 'normal', label: '进展' },
                { value: 'digest', label: '参考' },
              ]}
              onChange={(value) => updateFilter('priority', value)}
            />
          </div>
        </div>

        <Spin spinning={loading}>
          {panelBody}
        </Spin>
      </Card>

      <ReplayDrawer
        open={!!replayTask}
        taskId={replayTask}
        onClose={() => setReplayTask(null)}
      />
    </div>
  )
}
