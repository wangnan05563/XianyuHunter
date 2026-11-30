// FR-13（T06791）执行回放抽屉：订单页/行动中心/事件时间线共用入口。
// 展示五+一步链路（每步状态、耗时、错误码、操作者）、digest 防篡改徽标与脱敏诊断包下载。
import { useEffect, useState } from 'react'
import {
  Alert, Button, Descriptions, Drawer, Space, Table, Tag, Typography, message,
} from 'antd'
import { DownloadOutlined, ReloadOutlined, SafetyCertificateOutlined } from '@ant-design/icons'
import { replayApi, type ReplayData, type ReplayStep } from '../api/replay'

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

interface ReplayDrawerProps {
  open: boolean
  taskId: string | null
  traceId?: string | null
  onClose: () => void
}

export default function ReplayDrawer({ open, taskId, traceId, onClose }: ReplayDrawerProps) {
  const [data, setData] = useState<ReplayData | null>(null)
  const [intact, setIntact] = useState(true)
  const [loading, setLoading] = useState(false)

  const load = async (forceBuild: boolean) => {
    if (!taskId) return
    setLoading(true)
    try {
      const view =
        traceId && !forceBuild
          ? await replayApi.get(traceId)
          : forceBuild
            ? await replayApi.build(taskId, traceId ?? undefined)
            : await replayApi.latest(taskId)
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
            onClick={() => data?.trace_id && replayApi.downloadBundle(data.trace_id).catch((e) => message.error(String(e)))}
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
    </Drawer>
  )
}
