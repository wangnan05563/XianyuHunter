// FR-13（T06791）执行回放抽屉：订单页/行动中心/事件时间线共用入口。
// 展示五+一步链路（每步状态、耗时、错误码、操作者）、digest 防篡改徽标与脱敏诊断包下载。
import { useEffect, useState } from 'react'
import {
  Alert, Button, Descriptions, Drawer, Empty, Modal, Space, Spin, Table, Tag, Typography, message,
} from 'antd'
import { DownloadOutlined, ReloadOutlined, SafetyCertificateOutlined } from '@ant-design/icons'
import {
  replayApi,
  type ReplayBundlePreview,
  type ReplayData,
  type ReplayStep,
} from '../api/replay'

const STATUS_COLOR: Record<ReplayStep['status'], string> = {
  passed: 'green',
  failed: 'red',
  skipped: 'default',
}

const STATUS_LABEL: Record<ReplayStep['status'], string> = {
  passed: '通过',
  failed: '失败',
  skipped: '未到达',
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`
}

function bundleErrorMessage(err: unknown): string {
  const status = (err as { response?: { status?: number } })?.response?.status
  if (status === 409) return '回放摘要校验失败，内容疑似被篡改，禁止导出'
  if (status === 404) return '该链路暂无已落库回放，无法导出'
  return `导出前预览失败：${(err as Error)?.message ?? String(err)}`
}

interface ReplayDrawerProps {
  readonly open: boolean
  readonly taskId: string | null
  readonly traceId?: string | null
  readonly onClose: () => void
}

export default function ReplayDrawer({ open, taskId, traceId, onClose }: ReplayDrawerProps) {
  const [data, setData] = useState<ReplayData | null>(null)
  const [intact, setIntact] = useState(true)
  const [loading, setLoading] = useState(false)
  const [previewOpen, setPreviewOpen] = useState(false)
  const [preview, setPreview] = useState<ReplayBundlePreview | null>(null)
  const [previewLoading, setPreviewLoading] = useState(false)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [downloading, setDownloading] = useState(false)

  const load = async (forceBuild: boolean) => {
    if (!taskId) return
    setLoading(true)
    try {
      let view
      if (traceId && !forceBuild) {
        view = await replayApi.get(traceId)
      } else if (forceBuild) {
        view = await replayApi.build(taskId, traceId ?? undefined)
      } else {
        view = await replayApi.latest(taskId)
      }
      setData(view.replay)
      setIntact(view.intact)
    } catch (err) {
      message.error(`回放加载失败：${(err as Error)?.message ?? err}`)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    if (open) void load(false)
  }, [open, taskId, traceId]) // eslint-disable-line react-hooks/exhaustive-deps

  const openBundlePreview = async () => {
    if (!data?.trace_id) return
    setPreviewOpen(true)
    setPreview(null)
    setPreviewError(null)
    setPreviewLoading(true)
    try {
      const result = await replayApi.previewBundle(data.trace_id)
      setPreview(result)
      if (!result.intact) setPreviewError('回放摘要校验失败，内容疑似被篡改，禁止导出')
    } catch (err) {
      setPreviewError(bundleErrorMessage(err))
    } finally {
      setPreviewLoading(false)
    }
  }

  const closeBundlePreview = () => {
    if (downloading) return
    setPreviewOpen(false)
    setPreview(null)
    setPreviewError(null)
  }

  const confirmBundleDownload = async () => {
    if (!data?.trace_id || !preview?.intact || previewError) return
    setDownloading(true)
    try {
      await replayApi.downloadBundle(data.trace_id)
      message.success('脱敏诊断包已开始下载')
      setPreviewOpen(false)
      setPreview(null)
      setPreviewError(null)
    } catch (err) {
      setPreviewError(`诊断包下载失败：${(err as Error)?.message ?? String(err)}`)
    } finally {
      setDownloading(false)
    }
  }

  const stepColumns = [
    { title: '步骤', dataIndex: 'label', key: 'label', width: 90 },
    {
      title: '状态',
      dataIndex: 'status',
      key: 'status',
      width: 90,
      render: (s: ReplayStep['status']) => <Tag color={STATUS_COLOR[s]}>{STATUS_LABEL[s]}</Tag>,
    },
    {
      title: '耗时',
      dataIndex: 'duration_ms',
      key: 'duration_ms',
      width: 90,
      render: (ms: number) => `${(ms ?? 0)}ms`,
    },
    {
      title: '错误码/原因',
      dataIndex: 'error_code',
      key: 'error_code',
      render: (v: string | null) => v || '-',
    },
    { title: '操作者', dataIndex: 'operator', key: 'operator', width: 130, render: (v: string | null) => v || 'system' },
    {
      title: '事件',
      dataIndex: 'event_ids',
      key: 'event_ids',
      width: 70,
      render: (ids: number[]) => ids?.length ?? 0,
    },
  ]

  return (
    <Drawer
      title={`执行回放 ${data?.trace_id?.slice(0, 12) ?? ''}`}
      width={760}
      open={open}
      onClose={onClose}
      extra={(
        <Space>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load(true)}>
            重新构建
          </Button>
          <Button
            type="primary"
            icon={<DownloadOutlined />}
            disabled={!data?.trace_id || !intact}
            loading={previewLoading}
            onClick={() => void openBundlePreview()}
          >
            导出脱敏诊断包
          </Button>
        </Space>
      )}
    >
      {!intact && (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message="回放摘要校验失败：内容疑似被篡改，已禁止导出"
        />
      )}
      <Descriptions size="small" column={2} style={{ marginBottom: 12 }}>
        <Descriptions.Item label="任务">{data?.task_id ?? taskId ?? '-'}</Descriptions.Item>
        <Descriptions.Item label="轮次">{data?.run_id ?? '-'}</Descriptions.Item>
        <Descriptions.Item label="链路状态">{data?.run_status ?? '-'}</Descriptions.Item>
        <Descriptions.Item label="事件数">{data?.summary?.event_count ?? 0}</Descriptions.Item>
        <Descriptions.Item label="开始/结束">
          {`${data?.started_at ?? '-'} → ${data?.finished_at ?? '-'}`}
        </Descriptions.Item>
        <Descriptions.Item label="完整性">
          <Space size={4}>
            <SafetyCertificateOutlined style={{ color: intact ? '#52c41a' : '#ff4d4f' }} />
            <Typography.Text copyable={{ text: data?.digest ?? '' }} style={{ fontSize: 12 }}>
              {data?.digest?.slice(0, 16) ?? '-'}
            </Typography.Text>
          </Space>
        </Descriptions.Item>
      </Descriptions>
      <Table<ReplayStep>
        rowKey="key"
        size="small"
        loading={loading}
        columns={stepColumns}
        dataSource={data?.steps ?? []}
        pagination={false}
        locale={{ emptyText: '本轮无可回放事件' }}
      />

      <Modal
        title="导出前预览"
        open={previewOpen}
        width={640}
        onCancel={closeBundlePreview}
        confirmLoading={downloading}
        okText="确认导出"
        cancelText="取消"
        onOk={() => void confirmBundleDownload()}
        okButtonProps={{ disabled: !preview?.intact || previewLoading || !!previewError }}
        footer={previewError
          ? <Button onClick={closeBundlePreview}>关闭</Button>
          : undefined}
      >
        {previewLoading && (
          <div style={{ textAlign: 'center', padding: 32 }}><Spin /></div>
        )}
        {!previewLoading && previewError && (
          <Alert type="error" showIcon message={previewError} />
        )}
        {!previewLoading && !previewError && preview && (
          <Space direction="vertical" size={12} style={{ width: '100%' }}>
            <Descriptions size="small" column={1} bordered>
              <Descriptions.Item label="剔除聊天正文">
                {`${preview.privacy.chat_bodies_omitted} 条`}
              </Descriptions.Item>
              <Descriptions.Item label="聊天正文/凭据/地址导出">
                {preview.privacy.cookies_address_chat_exported ? '是' : '否'}
              </Descriptions.Item>
              <Descriptions.Item label="值级 PII 脱敏">
                {preview.privacy.value_level_pii_masking ? '已启用' : '未启用'}
              </Descriptions.Item>
              <Descriptions.Item label="文件清单">
                {`${preview.files.length} 个`}
              </Descriptions.Item>
            </Descriptions>
            <Table
              rowKey="name"
              size="small"
              pagination={false}
              dataSource={preview.files}
              columns={[
                { title: '文件', dataIndex: 'name', key: 'name', width: 130 },
                {
                  title: '大小',
                  dataIndex: 'size_bytes',
                  key: 'size_bytes',
                  width: 100,
                  render: (value: number) => formatBytes(value),
                },
                {
                  title: 'SHA256',
                  dataIndex: 'sha256',
                  key: 'sha256',
                  render: (value: string) => (
                    <Typography.Text code copyable={{ text: value }} style={{ fontSize: 11 }}>
                      {value?.slice(0, 16)}…
                    </Typography.Text>
                  ),
                },
              ]}
            />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {preview.privacy.note}
            </Typography.Text>
          </Space>
        )}
        {!previewLoading && !previewError && !preview && (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无预览数据" />
        )}
      </Modal>
    </Drawer>
  )
}
