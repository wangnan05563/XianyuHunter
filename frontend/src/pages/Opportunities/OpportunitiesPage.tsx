import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { App as AntdApp, Checkbox, Input, Modal, Segmented, Select, Spin, Tooltip } from 'antd'
import {
  opportunityApi,
  type OpportunityBatchAction,
  type OpportunityBatchCheck,
  type OpportunityBatchResult,
  type OpportunityItem,
  type OpportunityQueue,
  type OpportunitySort,
  type OpportunityStatus,
  type OpportunityView,
} from '../../api/opportunity'
import { taskApi } from '../../api/task'
import type { TaskOption } from '../../api/types'
import { DsButton, DsCard, DsEmptyState, DsStatus, DsTable } from '../../design-system'
import { formatShortDateTime } from '../../utils/timeFormat'
import OpportunityDetailDrawer from './OpportunityDetailDrawer'
import './OpportunitiesPage.css'

const STATUS_OPTIONS: Array<{ value: OpportunityStatus | ''; label: string }> = [
  { value: '', label: '全部' },
  { value: 'pending', label: '待决策' },
  { value: 'observing', label: '观察' },
  { value: 'needs_review', label: '需核验' },
  { value: 'executed', label: '已执行' },
  { value: 'missed', label: '已错过' },
]

const SORT_OPTIONS: Array<{ value: OpportunitySort; label: string }> = [
  { value: 'score', label: '综合排序' },
  { value: 'saving', label: '预计可省' },
  { value: 'freshness', label: '新鲜度' },
  { value: 'confidence', label: '可信度' },
  { value: 'price_asc', label: '价格从低到高' },
  { value: 'first_seen', label: '首见时间' },
]

const STATUS_TONE: Record<OpportunityStatus, 'neutral' | 'success' | 'warning' | 'danger' | 'info'> = {
  pending: 'warning',
  observing: 'info',
  needs_review: 'danger',
  executed: 'success',
  missed: 'neutral',
}

function money(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return `¥${value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

function batchStatusTone(status: OpportunityBatchResult['status']): 'success' | 'danger' | 'warning' {
  if (status === 'applied') return 'success'
  if (status === 'rejected') return 'danger'
  return 'warning'
}

function batchStatusLabel(status: OpportunityBatchResult['status']): string {
  if (status === 'applied') return '已执行'
  if (status === 'rejected') return '整批未执行'
  return '等待确认'
}

function canSelect(item: OpportunityItem): boolean {
  return item.status !== 'executed' && item.status !== 'missed'
}

function checkTone(status: OpportunityBatchCheck['status']): 'success' | 'danger' | 'warning' {
  if (status === 'pass') return 'success'
  return status === 'fail' ? 'danger' : 'warning'
}

function decisionTone(decision: OpportunityItem['decision']): 'neutral' | 'info' | 'warning' {
  if (decision?.action === 'approved') return 'info'
  if (decision?.action === 'dry_run') return 'warning'
  return 'neutral'
}

function BatchCheckList({ result }: { readonly result: OpportunityBatchResult }) {
  const navigate = useNavigate()
  return (
    <div className="opp-batch-review">
      <div className="opp-batch-summary">
        <DsStatus tone={batchStatusTone(result.status)}>
          {batchStatusLabel(result.status)}
        </DsStatus>
        <span>{result.message}</span>
      </div>
      {result.items.map((item) => (
        <section className="opp-batch-item" key={item.item_id}>
          <header className="opp-batch-item__head">
            <strong>{item.title || item.item_id}</strong>
            <DsStatus tone={item.passed ? 'success' : 'danger'}>{item.passed ? '检查通过' : '检查未通过'}</DsStatus>
          </header>
          <ul className="opp-batch-checks">
            {item.checks.map((check) => (
              <li className={`opp-batch-check is-${check.status}`} key={`${item.item_id}-${check.key}`}>
                <DsStatus tone={checkTone(check.status)}>{check.label}</DsStatus>
                <span>{check.detail}</span>
                {check.fix?.label && (check.fix.route
                  ? (
                    <DsButton size="small" type="link" onClick={() => navigate(check.fix?.route ?? '#')}>
                      {check.fix.label}
                    </DsButton>
                  )
                  : <span className="opp-batch-check__fix-hint">{check.fix.label}</span>)}
              </li>
            ))}
          </ul>
        </section>
      ))}
      <p className="opp-batch-audit">
        审计表 {result.audit.table} · 批次 {result.audit.batch_id.slice(0, 12)} · 写入 {result.audit.entries} 条
      </p>
    </div>
  )
}

function OpportunityActions({ item, onChange, onOpenDetail }: {
  readonly item: OpportunityItem
  readonly onChange: (item: OpportunityItem, status: 'pending' | 'observing') => void
  readonly onOpenDetail: (item: OpportunityItem) => void
}) {
  const detailButton = (
    <DsButton size="small" onClick={() => onOpenDetail(item)}>查看证据</DsButton>
  )
  if (item.status === 'pending') {
    return (
      <div className="opp-actions">
        {detailButton}
        <DsButton size="small" onClick={() => onChange(item, 'observing')}>加入观察</DsButton>
      </div>
    )
  }
  if (item.status === 'observing') {
    return (
      <div className="opp-actions">
        {detailButton}
        <DsButton size="small" type="primary" ghost onClick={() => onChange(item, 'pending')}>恢复待决策</DsButton>
      </div>
    )
  }
  return (
    <div className="opp-actions">
      {detailButton}
      <span className="opp-actions-hint">{item.status_reason}</span>
    </div>
  )
}

export default function OpportunitiesPage() { // NOSONAR - 机会队列页的状态编排与多分支渲染集中在此组件，拆分需跨十余个状态与回调，暂以可读性优先
  const { message } = AntdApp.useApp()
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const [data, setData] = useState<OpportunityQueue | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [status, setStatus] = useState<OpportunityStatus | ''>('pending')
  const [taskId, setTaskId] = useState<string>('')
  const [sort, setSort] = useState<OpportunitySort>('score')
  const [order, setOrder] = useState<'asc' | 'desc'>('desc')
  const [view, setView] = useState<'cards' | 'table'>('cards')
  const [qInput, setQInput] = useState('')
  const [q, setQ] = useState('')
  const [selectedView, setSelectedView] = useState<string>('')
  const [detailItemId, setDetailItemId] = useState<string | null>(null)
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [batchLoading, setBatchLoading] = useState(false)
  const [batchReview, setBatchReview] = useState<{ result: OpportunityBatchResult; itemIds: string[] } | null>(null)
  const [tasks, setTasks] = useState<TaskOption[]>([])
  const [saveOpen, setSaveOpen] = useState(false)
  const [saveName, setSaveName] = useState('')
  const requestId = useRef(0)
  const focusApplied = useRef(false)

  // 行动中心审批卡的深链 /opportunities?focus=<item_id>：只应用一次，
  // 之后用户再手动切筛选不会被 URL 反复拉回同一条抽屉。
  useEffect(() => {
    if (focusApplied.current) return
    const focus = searchParams.get('focus')
    if (focus) {
      setDetailItemId(focus)
      focusApplied.current = true
    }
  }, [searchParams])

  useEffect(() => {
    const timer = globalThis.setTimeout(() => setQ(qInput.trim()), 300)
    return () => globalThis.clearTimeout(timer)
  }, [qInput])

  useEffect(() => {
    taskApi.options()
      .then((res) => setTasks(res.items))
      .catch(() => setTasks([]))
  }, [])

  const load = useMemo(() => async () => {
    const id = ++requestId.current
    setLoading(true)
    setError(null)
    try {
      const res = await opportunityApi.list({
        status,
        task_id: taskId,
        q,
        sort,
        order,
        view_id: selectedView || undefined,
        limit: 100,
      })
      if (id === requestId.current) setData(res)
    } catch (e) {
      if (id === requestId.current) {
        setError(e instanceof Error ? e.message : '机会队列加载失败')
      }
    } finally {
      if (id === requestId.current) setLoading(false)
    }
  }, [status, taskId, q, sort, order, selectedView])

  useEffect(() => { void load() }, [load])

  useEffect(() => {
    if (!data) return
    const visible = new Set(data.items.filter(canSelect).map((item) => item.item_id))
    setSelectedIds((prev) => prev.filter((id) => visible.has(id)))
  }, [data])

  const counts = data?.counts
  const allTotal = counts ? Object.values(counts).reduce((sum, value) => sum + value, 0) : (data?.total ?? 0)
  const statusOptions = STATUS_OPTIONS.map((option) => ({
    value: option.value,
    label: option.value ? `${option.label} ${counts?.[option.value] ?? 0}` : `全部 ${allTotal}`,
  }))

  const currentFilters = useMemo(() => ({
    status: status || null,
    task_id: taskId || null,
    q: q || null,
    sort,
    order,
  }), [status, taskId, q, sort, order])

  const resetFilters = () => {
    setSelectedView('')
    setStatus('pending')
    setTaskId('')
    setQInput('')
    setQ('')
    setSort('score')
    setOrder('desc')
  }

  const applyView = (viewId: string) => {
    setSelectedView(viewId)
    const saved = data?.views.find((v) => v.id === viewId)
    if (!saved) return
    const filters = saved.filters
    setStatus(filters.status || '')
    setTaskId(filters.task_id || '')
    setQInput(filters.q || '')
    setQ(filters.q || '')
    setSort(filters.sort || 'score')
    setOrder(filters.order || 'desc')
  }

  const handleStatusChange = async (item: OpportunityItem, next: 'pending' | 'observing') => {
    try {
      await opportunityApi.updateStatus(item.item_id, next)
      message.success(next === 'observing' ? '已加入观察' : '已恢复待决策')
      await load()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '状态更新失败')
    }
  }

  const toggleSelect = (itemId: string, checked: boolean) => {
    setSelectedIds((prev) => {
      if (checked) return prev.includes(itemId) ? prev : [...prev, itemId]
      return prev.filter((id) => id !== itemId)
    })
  }

  const toggleSelectAll = (checked: boolean) => {
    if (!data) return
    setSelectedIds(checked ? data.items.filter(canSelect).map((item) => item.item_id) : [])
  }

  const handleBatch = async (action: OpportunityBatchAction) => {
    if (selectedIds.length === 0) {
      message.warning('请先勾选要批量处理的机会')
      return
    }
    const itemIds = [...selectedIds]
    setBatchLoading(true)
    try {
      const result = await opportunityApi.batch(action, itemIds)
      if (action === 'approve' || result.status !== 'applied') {
        setBatchReview({ result, itemIds })
        return
      }
      message.success(`${result.message} · 回执 ${result.batch_id.slice(0, 8)}`)
      setSelectedIds([])
      await load()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '批量操作失败')
    } finally {
      setBatchLoading(false)
    }
  }

  const handleApproveConfirm = async () => {
    if (!batchReview) return
    setBatchLoading(true)
    try {
      const result = await opportunityApi.batch('approve', batchReview.itemIds, { confirm: true })
      if (result.status === 'applied') {
        message.success(`${result.message} · 回执 ${result.batch_id.slice(0, 8)}`)
        setBatchReview(null)
        setSelectedIds([])
        await load()
      } else {
        setBatchReview({ result, itemIds: batchReview.itemIds })
        message.error(result.message)
      }
    } catch (e) {
      message.error(e instanceof Error ? e.message : '批准失败')
    } finally {
      setBatchLoading(false)
    }
  }

  const handleSaveView = async () => {
    const name = saveName.trim()
    if (!name) {
      message.warning('请先给视图起个名字')
      return
    }
    try {
      const saved = await opportunityApi.saveView(name, currentFilters)
      setSelectedView(saved.id)
      setSaveOpen(false)
      setSaveName('')
      message.success('视图已保存')
      await load()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '保存视图失败')
    }
  }

  const handleDeleteView = async () => {
    if (!selectedView) return
    try {
      await opportunityApi.deleteView(selectedView)
      setSelectedView('')
      message.success('视图已删除')
      await load()
    } catch (e) {
      message.error(e instanceof Error ? e.message : '删除视图失败')
    }
  }

  const columns = [
    {
      title: '商品',
      dataIndex: 'title',
      key: 'title',
      render: (_: unknown, item: OpportunityItem) => (
        <div className="opp-title-cell">
          <span className="opp-thumb" aria-hidden="true">{item.title.slice(0, 1)}</span>
          <div>
            <div className="opp-title">{item.title}</div>
            <div className="opp-subtitle">{item.task_name}</div>
          </div>
        </div>
      ),
    },
    {
      title: '价格 / 目标',
      key: 'price',
      render: (_: unknown, item: OpportunityItem) => (
        <div>
          <strong>{money(item.price)}</strong>
          <div className="opp-subtitle">目标 {money(item.target_price)}</div>
        </div>
      ),
    },
    {
      title: '预计可省',
      key: 'saving',
      render: (_: unknown, item: OpportunityItem) => <strong className="opp-saving">{money(item.estimated_saving)}</strong>,
    },
    {
      title: '可信度',
      key: 'confidence',
      render: (_: unknown, item: OpportunityItem) => `${item.score} 分`,
    },
    {
      title: '新鲜度',
      key: 'freshness',
      render: (_: unknown, item: OpportunityItem) => `${item.age_days} 天`,
    },
    {
      title: '状态',
      key: 'status',
      render: (_: unknown, item: OpportunityItem) => (
        <div className="opp-status-stack">
          <Tooltip title={item.status_reason}>
            <DsStatus tone={STATUS_TONE[item.status]}>{item.status_label}</DsStatus>
          </Tooltip>
          {item.decision && (
            <DsStatus tone={decisionTone(item.decision)}>{item.decision.label}</DsStatus>
          )}
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      render: (_: unknown, item: OpportunityItem) => (
        <OpportunityActions
          item={item}
          onChange={handleStatusChange}
          onOpenDetail={(target) => setDetailItemId(target.item_id)}
        />
      ),
    },
  ]

  const hasFilter = Boolean(q || taskId || status)

  let content: ReactNode
  if (error) {
    content = (
          <DsEmptyState variant="error" title="机会队列加载失败" description={error}
            action={<DsButton onClick={() => { void load() }}>重试</DsButton>} />
    )
  } else if (loading) {
    content = (
          <div className="opp-loading"><Spin /></div>
    )
  } else if (!data || data.items.length === 0) {
    content = (
          <DsEmptyState
            variant={hasFilter ? 'filtered' : 'empty'}
            title={hasFilter ? '当前筛选下没有机会' : '还没有评估通过的机会'}
            description={hasFilter ? '换个状态、任务或关键词，或清空筛选。' : '先让采集任务跑一轮评估，通过的商品会自动进入这里。'}
            action={hasFilter
              ? <DsButton onClick={resetFilters}>清空筛选</DsButton>
              : <DsButton type="primary" onClick={() => navigate('/tasks')}>去建采集任务</DsButton>}
          />
    )
  } else if (view === 'table') {
    content = (
          <DsTable<OpportunityItem>
            rowKey="item_id"
            columns={columns}
            dataSource={data.items}
            pagination={false}
            size="middle"
            rowSelection={{
              selectedRowKeys: selectedIds,
              onChange: (keys) => setSelectedIds(keys.map(String)),
              getCheckboxProps: (record) => ({ disabled: !canSelect(record) }),
            }}
          />
    )
  } else {
    content = (
          <div className="opp-grid">
            {data.items.map((item) => (
              <article className="opp-card" key={item.item_id}>
                <header className="opp-card__header">
                  <Checkbox
                    className="opp-card__select"
                    checked={selectedIds.includes(item.item_id)}
                    disabled={!canSelect(item)}
                    onChange={(e) => toggleSelect(item.item_id, e.target.checked)}
                    aria-label={`选择 ${item.title}`}
                  />
                  <span className="opp-thumb" aria-hidden="true">{item.title.slice(0, 1)}</span>
                  <div className="opp-card__title">
                    <h4>{item.title}</h4>
                    <p>{item.task_name}{item.region ? ` · ${item.region}` : ''}</p>
                  </div>
                  <div className="opp-status-stack">
                    <DsStatus tone={STATUS_TONE[item.status]}>{item.status_label}</DsStatus>
                    {item.decision && (
                      <DsStatus tone={decisionTone(item.decision)}>{item.decision.label}</DsStatus>
                    )}
                  </div>
                </header>
                <div className="opp-price-row">
                  <span className="opp-price">{money(item.price)}</span>
                  <span className="opp-target">目标 {money(item.target_price)}</span>
                  <strong className="opp-saving">省 {money(item.estimated_saving)}</strong>
                </div>
                <dl className="opp-factors">
                  <div><dt>可信度</dt><dd>{item.score} 分</dd></div>
                  <div><dt>新鲜度</dt><dd>{item.age_days} 天</dd></div>
                  <div><dt>综合分</dt><dd>{item.sort_factors.rank_score}</dd></div>
                  <div><dt>想看</dt><dd>{item.want_cnt}</dd></div>
                </dl>
                <p className="opp-reason">{item.status_reason}</p>
                <footer className="opp-card__footer">
                  <span>首见 {item.first_seen ? formatShortDateTime(item.first_seen, 'date') : '—'}</span>
                  <OpportunityActions
                    item={item}
                    onChange={handleStatusChange}
                    onOpenDetail={(target) => setDetailItemId(target.item_id)}
                  />
                </footer>
              </article>
            ))}
          </div>
    )
  }

  return (
    <div className="opp-page">
      <DsCard
        title="机会中心"
        subtitle="评估通过的商品投影为机会：先按「预期收益 × 可信度 × 新鲜度」排序，再按状态分组决策。"
        extra={(
          <div className="opp-view-actions">
            <Select
              size="small"
              allowClear
              aria-label="套用保存视图"
              placeholder="套用保存视图"
              value={selectedView || undefined}
              options={(data?.views ?? []).map((v: OpportunityView) => ({ value: v.id, label: v.name }))}
              onChange={(value) => (value ? applyView(value) : setSelectedView(''))}
              style={{ width: 150 }}
            />
            <DsButton size="small" onClick={() => setSaveOpen(true)}>保存视图</DsButton>
            {selectedView && <DsButton size="small" danger onClick={handleDeleteView}>删除视图</DsButton>}
          </div>
        )}
      >
        <div className="opp-toolbar">
          <Segmented
            options={statusOptions}
            value={status}
            onChange={(value) => { setSelectedView(''); setStatus(value) }}
          />
          <Input.Search
            allowClear
            aria-label="搜索商品标题"
            placeholder="搜索商品标题"
            value={qInput}
            onChange={(e) => setQInput(e.target.value)}
            style={{ width: 220 }}
          />
          <Select
            allowClear
            aria-label="按任务筛选机会"
            placeholder="全部任务"
            value={taskId || undefined}
            options={tasks.map((task) => ({ value: task.id, label: task.name }))}
            onChange={(value) => { setSelectedView(''); setTaskId(value || '') }}
            style={{ width: 180 }}
          />
          <Select
            aria-label="机会排序方式"
            value={sort}
            options={SORT_OPTIONS}
            onChange={(value) => { setSelectedView(''); setSort(value) }}
            style={{ width: 160 }}
          />
          <Segmented
            options={[{ label: '卡片', value: 'cards' }, { label: '表格', value: 'table' }]}
            value={view}
            onChange={(value) => setView(value as 'cards' | 'table')}
          />
        </div>

        <div className="opp-sort-note">
          <strong>排序口径：</strong>
          {data?.sort.formula || 'rank_score = 可省 × 可信度 × 新鲜度'}
          <span> · {data?.sort.explain || '每个因子可在卡片中核对'}</span>
        </div>

        {data && data.items.length > 0 && (
          <>
            <div className="opp-batch-bar" aria-label="批量决策工具栏">
              <div className="opp-batch-count">
                已选 <strong>{selectedIds.length}</strong> 条
                <Checkbox
                  className="opp-batch-select-all"
                  checked={selectedIds.length > 0 && selectedIds.length === data.items.filter(canSelect).length}
                  indeterminate={selectedIds.length > 0 && selectedIds.length < data.items.filter(canSelect).length}
                  onChange={(e) => toggleSelectAll(e.target.checked)}
                >
                  全选当前页
                </Checkbox>
              </div>
              <div className="opp-batch-actions">
                <DsButton size="small" loading={batchLoading} disabled={selectedIds.length === 0}
                  onClick={() => { void handleBatch('observe') }}>批量观察</DsButton>
                <DsButton size="small" danger loading={batchLoading} disabled={selectedIds.length === 0}
                  onClick={() => { void handleBatch('ignore') }}>批量忽略</DsButton>
                <DsButton size="small" loading={batchLoading} disabled={selectedIds.length === 0}
                  onClick={() => { void handleBatch('dry_run') }}>批量演练</DsButton>
                <DsButton size="small" type="primary" loading={batchLoading} disabled={selectedIds.length === 0}
                  onClick={() => { void handleBatch('approve') }}>批量批准</DsButton>
                {selectedIds.length > 0 && (
                  <DsButton size="small" type="text" onClick={() => setSelectedIds([])}>清空</DsButton>
                )}
              </div>
            </div>
            <p className="opp-batch-hint">
              批准属于危险动作，会先逐条检查登录态、价格、额度、重复与地址；任一检查失败整批不执行。
              批量演练只落演练记录，不产生真实订单。
            </p>
          </>
        )}

        {content}
      </DsCard>

      <OpportunityDetailDrawer
        itemId={detailItemId}
        open={Boolean(detailItemId)}
        onClose={() => setDetailItemId(null)}
        onSelectItem={(nextItemId) => setDetailItemId(nextItemId)}
      />

      <Modal
        title={batchReview?.result.status === 'confirmation_required' ? '批准前服务端检查' : '批量操作结果'}
        open={Boolean(batchReview)}
        width={760}
        onCancel={() => setBatchReview(null)}
        footer={(
          <div className="opp-batch-modal-foot">
            <DsButton onClick={() => setBatchReview(null)}>
              {batchReview?.result.status === 'confirmation_required' ? '返回修改' : '关闭'}
            </DsButton>
            {batchReview?.result.status === 'confirmation_required' && (
              <DsButton
                type="primary"
                loading={batchLoading}
                disabled={!batchReview.result.items.every((item) => item.passed)}
                onClick={() => { void handleApproveConfirm() }}
              >
                确认批准
              </DsButton>
            )}
          </div>
        )}
      >
        {batchReview && <BatchCheckList result={batchReview.result} />}
      </Modal>

      <Modal
        title="保存机会视图"
        open={saveOpen}
        onCancel={() => setSaveOpen(false)}
        onOk={handleSaveView}
        okText="保存"
        cancelText="取消"
      >
        <p>保存当前的筛选与排序，下次可直接套用。</p>
        <Input
          aria-label="保存视图名称"
          value={saveName}
          onChange={(e) => setSaveName(e.target.value)}
          placeholder="例如：只看待决策高可省"
          maxLength={40}
          onPressEnter={handleSaveView}
        />
      </Modal>
    </div>
  )
}
