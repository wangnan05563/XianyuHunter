/**
 * FR-17 熔断控制台（T06794）
 * 五类熔断源聚合视图 + 解除（原因 + 二次确认）+ 降速期实时显示
 */
import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Badge, Button, Card, Collapse, Empty, Input, Modal, Space, Table, Tag,
  Tooltip, Typography, message,
} from 'antd'
import {
  AuditOutlined, DashboardOutlined, PoweroffOutlined, ReloadOutlined,
} from '@ant-design/icons'
import {
  circuitApi,
  type CircuitHistoryItem,
  type CircuitSnapshot,
  type CircuitSourceKey,
} from '../../api/circuit'

const { Text, Paragraph } = Typography

const OVERALL_TAG: Record<CircuitSnapshot['overall'], { color: string; label: string }> = {
  open: { color: 'red', label: '熔断中' },
  ramp: { color: 'orange', label: '降速期' },
  closed: { color: 'green', label: '运行正常' },
}

const SOURCE_LABELS: Record<CircuitSourceKey, string> = {
  consecutive_failures: '连续失败（WAF）',
  captcha_block: '验证码拦截',
  abnormal_login: '异常登录',
  task_failure_threshold: '任务失败阈值',
  global_pause: '全局暂停',
}

export default function CircuitConsole() {
  const [snapshot, setSnapshot] = useState<CircuitSnapshot | null>(null)
  const [history, setHistory] = useState<CircuitHistoryItem[]>([])
  const [loading, setLoading] = useState(false)
  const [releaseTarget, setReleaseTarget] = useState<CircuitSourceKey | null>(null)
  const [reason, setReason] = useState('')
  const [confirm, setConfirm] = useState(false)
  const [submitting, setSubmitting] = useState(false)

  const refresh = useCallback(async () => {
    setLoading(true)
    try {
      const [status, hist] = await Promise.all([
        circuitApi.getStatus(),
        circuitApi.getHistory(20),
      ])
      setSnapshot(status.circuit)
      setHistory(hist.items)
    } catch (e) {
      message.error(`熔断状态读取失败：${(e as Error).message}`)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    refresh()
  }, [refresh])

  const openRelease = (key: CircuitSourceKey) => {
    setReleaseTarget(key)
    setReason('')
    setConfirm(false)
  }

  const doRelease = async () => {
    if (!releaseTarget) return
    if (!reason.trim()) {
      message.warning('解除熔断必须填写原因')
      return
    }
    if (!confirm) {
      message.warning('请勾选二次确认')
      return
    }
    setSubmitting(true)
    try {
      const res = await circuitApi.release({
        source: releaseTarget,
        reason: reason.trim(),
        confirm: true,
      })
      if (res.status === 'confirmation_required') {
        message.info(res.message || '需要二次确认')
      } else {
        message.success(`已解除：${SOURCE_LABELS[releaseTarget]}`)
        setReleaseTarget(null)
        refresh()
      }
    } catch (e) {
      message.error(`解除失败：${(e as Error).message}`)
    } finally {
      setSubmitting(false)
    }
  }

  if (!snapshot) {
    return (
      <Card title="熔断控制台" loading={loading}>
        <Empty description="正在读取熔断状态…" />
      </Card>
    )
  }

  const tag = OVERALL_TAG[snapshot.overall]

  return (
    <>
      <Card
        title={
          <Space>
            <DashboardOutlined />
            <span>熔断控制台</span>
            <Tag color={tag.color}>{`${tag.label}（${snapshot.triggered_count} 项触发）`}</Tag>
            {snapshot.ramp.in_ramp && (
              <Tooltip title="熔断解除后先降速再全速">
                <Badge
                  status="processing"
                  text={`降速中 ${Math.round(snapshot.ramp.rate_factor * 100)}% · 剩余 ${Math.round(snapshot.ramp.remaining_sec)}s`}
                />
              </Tooltip>
            )}
          </Space>
        }
        extra={
          <Button icon={<ReloadOutlined />} onClick={refresh} loading={loading}>
            重新读取
          </Button>
        }
      >
        {snapshot.affected_scopes.length > 0 && (
          <Alert
            type="warning"
            showIcon
            style={{ marginBottom: 12 }}
            message={`影响范围：${snapshot.affected_scopes.join(' / ')}`}
          />
        )}
        <Table
          size="small"
          pagination={false}
          rowKey="key"
          dataSource={snapshot.sources}
          columns={[
            {
              title: '熔断源',
              dataIndex: 'label',
              render: (label: string, row) => (
                <Space>
                  <Text strong={row.triggered}>{label}</Text>
                  {row.triggered ? <Tag color="red">触发</Tag> : <Tag>正常</Tag>}
                </Space>
              ),
            },
            {
              title: '影响阶段',
              dataIndex: 'scopes',
              render: (scopes: string[]) =>
                scopes.length ? scopes.map((s) => <Tag key={s}>{s}</Tag>) : <Text type="secondary">—</Text>,
            },
            {
              title: '受影响项',
              render: (_: unknown, row) => {
                const items = [
                  ...row.affected_task_ids.map((t) => `任务#${t}`),
                  ...row.affected_user_ids.map((u) => `账号:${u}`),
                ]
                return items.length ? items.slice(0, 5).join(', ') : <Text type="secondary">—</Text>
              },
            },
            {
              title: '操作',
              render: (_: unknown, row) =>
                row.triggered ? (
                  <Button
                    size="small"
                    danger
                    icon={<PoweroffOutlined />}
                    onClick={() => openRelease(row.key)}
                  >
                    解除
                  </Button>
                ) : (
                  <Text type="secondary">—</Text>
                ),
            },
          ]}
        />
      </Card>

      <Card style={{ marginTop: 12 }}>
        <Collapse
          ghost
          items={[
            {
              key: 'history',
              label: (
                <Space>
                  <AuditOutlined />
                  {`熔断解除审计（近 ${history.length} 条）`}
                </Space>
              ),
              children: history.length ? (
                <Table
                  size="small"
                  pagination={false}
                  rowKey="id"
                  dataSource={history}
                  columns={[
                    { title: '时间', dataIndex: 'created_at', width: 180 },
                    {
                      title: '熔断源',
                      dataIndex: 'source',
                      render: (s: CircuitSourceKey) => SOURCE_LABELS[s] || s,
                    },
                    { title: '原因', dataIndex: 'reason' },
                    {
                      title: '动作',
                      dataIndex: 'actions',
                      render: (a: string[]) => (a || []).join(','),
                    },
                    { title: '操作人', dataIndex: 'by', width: 100 },
                  ]}
                />
              ) : (
                <Empty description="暂无解除记录" />
              ),
            },
          ]}
        />
      </Card>

      <Modal
        open={!!releaseTarget}
        title={releaseTarget ? `解除熔断：${SOURCE_LABELS[releaseTarget]}` : ''}
        okText="确认解除"
        cancelText="取消"
        okButtonProps={{ danger: true, loading: submitting, disabled: !confirm || !reason.trim() }}
        onOk={doRelease}
        onCancel={() => setReleaseTarget(null)}
      >
        <Paragraph>解除后系统进入降速期（约 2 分钟），请求间隔从 3.3× 平滑回落到 1×，避免二次触发风控。</Paragraph>
        <Input.TextArea
          rows={3}
          placeholder="请填写解除原因（必填，将写入审计）"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          maxLength={200}
          showCount
        />
        <div style={{ marginTop: 12 }}>
          <label>
            <input
              type="checkbox"
              checked={confirm}
              onChange={(e) => setConfirm(e.target.checked)}
            />
            <span style={{ marginLeft: 8 }}>我已确认此操作，并了解解除后需人工观察一段时间</span>
          </label>
        </div>
      </Modal>
    </>
  )
}
