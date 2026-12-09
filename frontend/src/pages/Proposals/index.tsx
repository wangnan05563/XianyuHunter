/**
 * FR-30 提案审批中心（T06880）
 *
 * 只做展示与确认：列表/详情读后端，diff、impact、undo 均按后端返回值渲染；
 * 确认令牌由用户一次性粘贴，不持久化；不在前端执行或推算任何变更。
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, Button, Card, Descriptions, Drawer, Empty, Input, Popconfirm, Select, Space,
  Spin, Table, Tag, Typography, message,
} from 'antd'
import type { TableColumnsType } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import {
  proposalApi,
  type Proposal,
  type ProposalDiffItem,
} from '@/api/proposals'
import { formatDateTime as formatDateTimeValue } from '@/utils/timeFormat'
import {
  pc,
  PROPOSAL_ERROR_FALLBACK,
  PROPOSAL_KIND_LABEL,
  PROPOSAL_OP_LABEL,
  PROPOSAL_STATUS,
  PROPOSAL_STATUS_LABEL,
} from './copy'

const STATUS_COLOR: Record<string, string> = {
  pending: 'blue',
  expired: 'orange',
  executed: 'green',
  confirmed: 'processing',
  failed: 'red',
  rejected: 'default',
}

const OP_COLOR: Record<string, string> = {
  add: 'green',
  modify: 'blue',
  remove: 'red',
}

function utcDate(value: string | null): Date | null {
  if (!value) return null
  // 后端 DateTime 列存 naive UTC，isoformat 不带时区；直接 new Date 会被当作本地时间
  const normalized = /Z$|[+-]\d{2}:\d{2}$/.test(value) ? value : `${value}Z`
  const date = new Date(normalized)
  return Number.isNaN(date.getTime()) ? null : date
}

function formatDateTime(value: string | null): string {
  const date = utcDate(value)
  if (!date) return '—'
  return formatDateTimeValue(date)
}

function statusLabel(status: string): string {
  return PROPOSAL_STATUS_LABEL[status] || status
}

function kindLabel(kind: string): string {
  return PROPOSAL_KIND_LABEL[kind] || kind
}

function opLabel(op: string): string {
  return PROPOSAL_OP_LABEL[op] || op
}

/** 将 axios 错误转成中文提示；优先使用后端 detail，缺失时按 403/409/410 兜底。 */
export function proposalErrorMessage(error: unknown, fallback: string): string {
  const err = error as {
    response?: { status?: number; data?: { detail?: unknown } }
    message?: string
  }
  let detail = err?.response?.data?.detail
  if (Array.isArray(detail)) {
    detail = detail
      .map((item) => (typeof item === 'string' ? item : JSON.stringify(item)))
      .join('；')
  }
  if (typeof detail === 'string' && detail.trim()) return detail
  const status = err?.response?.status
  if (status && PROPOSAL_ERROR_FALLBACK[status]) return PROPOSAL_ERROR_FALLBACK[status]
  return err?.message || fallback
}

function JsonBlock({ value }: { readonly value: Record<string, unknown> }) {
  if (!value || Object.keys(value).length === 0) {
    return <Typography.Text type="secondary">—</Typography.Text>
  }
  return (
    <pre
      style={{
        margin: 0, padding: 8, background: '#fafafa', borderRadius: 6,
        fontSize: 12, whiteSpace: 'pre-wrap', wordBreak: 'break-all',
      }}
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  )
}

function DiffTable({ diff }: { readonly diff: ProposalDiffItem[] }) {
  if (!diff.length) {
    return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={pc('diffEmpty')} />
  }
  return (
    <Table<ProposalDiffItem>
      rowKey={(row) => `${row.path}-${row.op}`}
      size="small"
      pagination={false}
      dataSource={diff}
      scroll={{ x: 720 }}
      columns={[
        {
          title: pc('diffPath'),
          dataIndex: 'path',
          width: 220,
          render: (value: string) => (
            <Typography.Text code copyable={{ text: value }}>{value}</Typography.Text>
          ),
        },
        {
          title: pc('diffOp'),
          dataIndex: 'op',
          width: 90,
          render: (value: string) => (
            <Tag color={OP_COLOR[value] || 'default'}>{opLabel(value)}</Tag>
          ),
        },
        {
          title: pc('diffOld'),
          dataIndex: 'old',
          width: 190,
          render: (value: string) => (
            <Typography.Text type="secondary" style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
              {value || '—'}
            </Typography.Text>
          ),
        },
        {
          title: pc('diffNew'),
          dataIndex: 'new',
          render: (value: string) => (
            <Typography.Text style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
              {value || '—'}
            </Typography.Text>
          ),
        },
      ]}
    />
  )
}

function UndoBlock({ undo }: { readonly undo: Proposal['undo'] }) {
  const originals = Object.entries(undo?.originals || {})
  return (
    <Space direction="vertical" size={8} style={{ width: '100%' }}>
      <Descriptions
        size="small"
        column={1}
        items={[
          { key: 'method', label: pc('undoMethod'), children: undo?.method || '—' },
          ...(undo?.task_id
            ? [{ key: 'task', label: pc('undoTask'), children: undo.task_id }]
            : []),
          ...(undo?.item_ids?.length
            ? [{ key: 'items', label: pc('undoItems'), children: undo.item_ids.join('、') }]
            : []),
          ...(undo?.backup_hint
            ? [{ key: 'backup', label: pc('undoBackup'), children: undo.backup_hint }]
            : []),
        ]}
      />
      {originals.length > 0 && (
        <>
          <Typography.Text strong>{pc('undoOriginals')}</Typography.Text>
          <Descriptions
            size="small"
            column={1}
            items={originals.map(([path, value]) => ({
              key: path,
              label: <Typography.Text code>{path}</Typography.Text>,
              children: (
                <Typography.Text style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>
                  {value || '—'}
                </Typography.Text>
              ),
            }))}
          />
        </>
      )}
    </Space>
  )
}

export default function ProposalsPage() {
  const [statusFilter, setStatusFilter] = useState('')
  const [items, setItems] = useState<Proposal[]>([])
  const [listLoading, setListLoading] = useState(true)
  const [listError, setListError] = useState<string | null>(null)

  const [detailOpen, setDetailOpen] = useState(false)
  const [detail, setDetail] = useState<Proposal | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [confirmToken, setConfirmToken] = useState('')
  const [acting, setActing] = useState<'confirm' | 'reject' | null>(null)
  const [now, setNow] = useState(() => Date.now())

  const loadList = useCallback(async () => {
    setListLoading(true)
    setListError(null)
    try {
      const res = await proposalApi.list(statusFilter)
      setItems(res.items)
    } catch (e) {
      setListError(proposalErrorMessage(e, pc('loadFailed')))
    } finally {
      setListLoading(false)
    }
  }, [statusFilter])

  useEffect(() => {
    void loadList()
  }, [loadList])

  // 只在待确认详情上跑倒计时；过期后禁用执行/拒绝，避免把服务端 410 当成功前置
  useEffect(() => {
    if (!detail || detail.status !== PROPOSAL_STATUS.PENDING) return undefined
    setNow(Date.now())
    const timer = globalThis.setInterval(() => setNow(Date.now()), 1000)
    return () => globalThis.clearInterval(timer)
  }, [detail])

  const secondsLeft = useMemo(() => {
    if (!detail?.expires_at) return null
    const expires = utcDate(detail.expires_at)
    if (!expires) return null
    return Math.max(0, Math.floor((expires.getTime() - now) / 1000))
  }, [detail, now])

  const effectiveExpired = detail?.status === PROPOSAL_STATUS.EXPIRED
    || (detail?.status === PROPOSAL_STATUS.PENDING && secondsLeft !== null && secondsLeft <= 0)
  const canAct = detail?.status === PROPOSAL_STATUS.PENDING && !effectiveExpired

  const openDetail = async (id: string) => {
    setDetailOpen(true)
    setDetail(null)
    setDetailError(null)
    setConfirmToken('')
    setDetailLoading(true)
    try {
      setDetail(await proposalApi.get(id))
    } catch (e) {
      setDetailError(proposalErrorMessage(e, pc('detailFailed')))
    } finally {
      setDetailLoading(false)
    }
  }

  const closeDetail = () => {
    setDetailOpen(false)
    setConfirmToken('')
    setDetailError(null)
  }

  const refreshDetail = async (id: string) => {
    try {
      setDetail(await proposalApi.get(id))
    } catch (e) {
      setDetailError(proposalErrorMessage(e, pc('detailFailed')))
    }
  }

  const handleConfirm = async () => {
    if (!detail) return
    if (!confirmToken.trim()) {
      message.warning(pc('tokenRequired'))
      return
    }
    setActing('confirm')
    try {
      await proposalApi.confirm(detail.id, confirmToken.trim())
      setConfirmToken('')
      message.success(pc('confirmOk'))
      await loadList()
      await refreshDetail(detail.id)
    } catch (e) {
      message.error(
        `${pc('confirmFailed')}：${proposalErrorMessage(e, pc('confirmFailed'))}`,
      )
    } finally {
      setActing(null)
    }
  }

  const handleReject = async () => {
    if (!detail) return
    setActing('reject')
    try {
      await proposalApi.reject(detail.id)
      message.success(pc('rejectOk'))
      await loadList()
      await refreshDetail(detail.id)
    } catch (e) {
      message.error(
        `${pc('rejectFailed')}：${proposalErrorMessage(e, pc('rejectFailed'))}`,
      )
    } finally {
      setActing(null)
    }
  }

  const columns: TableColumnsType<Proposal> = [
    {
      title: pc('titleColumn'), dataIndex: 'title', key: 'title',
      render: (value, record) => (
        <Space direction="vertical" size={0}>
          <Typography.Text strong>{String(value || '')}</Typography.Text>
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {kindLabel(record.kind)} · {record.source || '—'}
          </Typography.Text>
        </Space>
      ),
    },
    {
      title: pc('statusLabel'), dataIndex: 'status', key: 'status', width: 110,
      render: (value, record) => {
        const expired = record.status === PROPOSAL_STATUS.PENDING && record.expires_at
          && (utcDate(record.expires_at)?.getTime() ?? Infinity) <= Date.now()
        const shown = expired ? PROPOSAL_STATUS.EXPIRED : String(value || '')
        return (
          <Tag color={STATUS_COLOR[shown] || 'default'} data-testid={`proposal-status-${shown}`}>
            {statusLabel(shown)}
          </Tag>
        )
      },
    },
    {
      title: pc('created'), dataIndex: 'created_at', key: 'created_at', width: 170,
      render: (value) => formatDateTime(value as string | null),
    },
    {
      title: pc('expiresAt'), dataIndex: 'expires_at', key: 'expires_at', width: 170,
      render: (value) => formatDateTime(value as string | null),
    },
    {
      title: pc('actionColumn'), key: 'actions', width: 110,
      render: (_value, record) => (
        <Button type="link" size="small" onClick={() => void openDetail(record.id)}>
          {pc('view')}
        </Button>
      ),
    },
  ]

  const detailRows = detail ? [
    { key: 'kind', label: pc('kind'), children: kindLabel(detail.kind) },
    { key: 'source', label: pc('source'), children: detail.source || '—' },
    {
      key: 'status', label: pc('statusLabel'),
      children: (
        <Tag color={STATUS_COLOR[effectiveExpired ? PROPOSAL_STATUS.EXPIRED : detail.status] || 'default'}>
          {statusLabel(effectiveExpired ? PROPOSAL_STATUS.EXPIRED : detail.status)}
        </Tag>
      ),
    },
    { key: 'created', label: pc('created'), children: formatDateTime(detail.created_at) },
    { key: 'expires', label: pc('expiresAt'), children: formatDateTime(detail.expires_at) },
  ] : []

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      <Card>
        <Space direction="vertical" size={4} style={{ width: '100%' }}>
          <Typography.Title level={4} style={{ margin: 0 }}>{pc('title')}</Typography.Title>
          <Typography.Text type="secondary">{pc('subtitle')}</Typography.Text>
        </Space>
      </Card>

      <Card
        title={`${pc('title')}（${items.length}）`}
        extra={(
          <Space>
            <Select
              aria-label={pc('filterLabel')}
              style={{ width: 150 }}
              value={statusFilter}
              onChange={(value) => setStatusFilter(value)}
              options={[
                { value: '', label: pc('all') },
                { value: PROPOSAL_STATUS.PENDING, label: statusLabel(PROPOSAL_STATUS.PENDING) },
                { value: PROPOSAL_STATUS.EXPIRED, label: statusLabel(PROPOSAL_STATUS.EXPIRED) },
                { value: PROPOSAL_STATUS.EXECUTED, label: statusLabel(PROPOSAL_STATUS.EXECUTED) },
                { value: PROPOSAL_STATUS.REJECTED, label: statusLabel(PROPOSAL_STATUS.REJECTED) },
                { value: PROPOSAL_STATUS.FAILED, label: statusLabel(PROPOSAL_STATUS.FAILED) },
              ]}
            />
            <Button icon={<ReloadOutlined />} loading={listLoading} onClick={() => void loadList()}>
              {pc('refresh')}
            </Button>
          </Space>
        )}
      >
        {listError && (
          <Alert
            type="error"
            showIcon
            message={pc('loadFailed')}
            description={listError}
            action={<Button size="small" onClick={() => void loadList()}>{pc('retry')}</Button>}
            style={{ marginBottom: 12 }}
          />
        )}
        <Table<Proposal>
          rowKey="id"
          size="middle"
          loading={listLoading}
          dataSource={items}
          columns={columns}
          pagination={{ pageSize: 10, hideOnSinglePage: true }}
          locale={{
            emptyText: listLoading ? ' ' : <Empty description={pc('empty')} />,
          }}
        />
      </Card>

      <Drawer
        title={pc('detailTitle')}
        width={760}
        open={detailOpen}
        onClose={closeDetail}
        extra={<Button onClick={closeDetail}>{pc('close')}</Button>}
      >
        {detailLoading && (
          <div style={{ textAlign: 'center', padding: 48 }}><Spin size="large" /></div>
        )}
        {!detailLoading && detailError && (
          <Alert
            type="error"
            showIcon
            message={pc('detailFailed')}
            description={detailError}
          />
        )}
        {!detailLoading && !detailError && detail && (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Typography.Title level={5} style={{ margin: 0 }}>{detail.title}</Typography.Title>
            <Descriptions size="small" column={2} items={detailRows} />

            {detail.status === PROPOSAL_STATUS.PENDING && effectiveExpired && (
              <Alert type="warning" showIcon message={pc('expiredHint')} />
            )}
            {detail.status === PROPOSAL_STATUS.EXPIRED && (
              <Alert type="warning" showIcon message={pc('expiredHint')} />
            )}
            {detail.status === PROPOSAL_STATUS.FAILED && detail.error_message && (
              <Alert
                type="error"
                showIcon
                message={pc('error')}
                description={detail.error_message}
              />
            )}
            {detail.status === PROPOSAL_STATUS.REJECTED && (
              <Alert type="info" showIcon message={statusLabel(PROPOSAL_STATUS.REJECTED)} />
            )}
            {detail.status === PROPOSAL_STATUS.CONFIRMED && (
              <Alert type="info" showIcon message={statusLabel(PROPOSAL_STATUS.CONFIRMED)} />
            )}

            <div>
              <Typography.Title level={5}>{pc('diffTitle')}</Typography.Title>
              <DiffTable diff={detail.diff} />
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {pc('sensitiveNote')}
              </Typography.Text>
            </div>

            <div>
              <Typography.Title level={5}>{pc('impact')}</Typography.Title>
              {detail.impact.length > 0 ? (
                <ul style={{ margin: 0, paddingLeft: 20 }}>
                  {detail.impact.map((item) => <li key={item}>{item}</li>)}
                </ul>
              ) : <Typography.Text type="secondary">—</Typography.Text>}
            </div>

            <div>
              <Typography.Title level={5}>{pc('undo')}</Typography.Title>
              <UndoBlock undo={detail.undo} />
            </div>

            {(detail.status === PROPOSAL_STATUS.EXECUTED || detail.status === PROPOSAL_STATUS.FAILED) && (
              <div>
                <Typography.Title level={5}>{pc('result')}</Typography.Title>
                <JsonBlock value={detail.result || {}} />
              </div>
            )}

            {detail.status === PROPOSAL_STATUS.PENDING && (
              <>
                <div>
                  <Typography.Title level={5}>{pc('tokenLabel')}</Typography.Title>
                  <Space direction="vertical" size={6} style={{ width: '100%' }}>
                    <Input.Password
                      aria-label={pc('tokenLabel')}
                      placeholder={pc('tokenPlaceholder')}
                      value={confirmToken}
                      onChange={(e) => setConfirmToken(e.target.value)}
                      autoComplete="off"
                      disabled={!canAct || acting !== null}
                      data-testid="proposal-confirm-token"
                    />
                    <Typography.Text type={secondsLeft !== null && secondsLeft <= 60 ? 'warning' : 'secondary'}>
                      {secondsLeft === null
                        ? pc('expiresUnknown')
                        : secondsLeft > 0
                          ? pc('expiresIn', { seconds: secondsLeft })
                          : pc('expiredHint')}
                    </Typography.Text>
                    <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                      {pc('tokenHint')}
                    </Typography.Text>
                  </Space>
                </div>
                <Space>
                  <Button
                    type="primary"
                    loading={acting === 'confirm'}
                    disabled={!canAct || acting !== null}
                    onClick={() => void handleConfirm()}
                  >
                    {pc('confirm')}
                  </Button>
                  <Popconfirm
                    title={pc('rejectConfirm')}
                    okText={pc('reject')}
                    cancelText={pc('cancel')}
                    okButtonProps={{ danger: true }}
                    onConfirm={() => void handleReject()}
                  >
                    <Button danger loading={acting === 'reject'} disabled={!canAct || acting !== null}>
                      {pc('reject')}
                    </Button>
                  </Popconfirm>
                </Space>
              </>
            )}
          </Space>
        )}
      </Drawer>
    </div>
  )
}

