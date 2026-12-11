/**
 * FR-15 账号矩阵（T06792）：一屏看清每个账号"能不能跑"。
 *
 * 列 = PRD 七要素：在线状态 / 健康分（可展开扣分原因）/ Cookie 年龄 /
 * 最近成功 / 绑定任务 / 代理 / 风险标签。数据来自只读聚合端点
 * /api/auth/accounts/matrix，逐账号独立计算，切换账号不互相污染。
 */
import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Badge, Button, Card, Col, Progress, Row, Space, Statistic, Table, Tag, Tooltip, Typography,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { LinkOutlined, ReloadOutlined, SafetyCertificateOutlined } from '@ant-design/icons'
import { authApi, type AccountMatrixResult, type AccountMatrixRow } from '../../api/auth'
import DiagnosticsPanel from './DiagnosticsPanel'
import { Link } from 'react-router-dom'

const { Text } = Typography

function formatAgeDays(days: number | null | undefined): string {
  if (days === null || days === undefined) return '—'
  if (days < 1) return '今天内'
  return `${Math.round(days)} 天`
}

function formatRelative(iso: string | null | undefined): string {
  if (!iso) return '无记录'
  const t = new Date(iso).getTime()
  if (Number.isNaN(t)) return iso
  const mins = Math.max(0, Math.round((Date.now() - t) / 60000))
  if (mins < 60) return `${mins} 分钟前`
  const hours = Math.round(mins / 60)
  if (hours < 24) return `${hours} 小时前`
  return `${Math.round(hours / 24)} 天前`
}

const STATUS_BADGE: Record<string, { status: 'success' | 'warning' | 'error' | 'default'; text: string }> = {
  active: { status: 'success', text: '在线' },
  expired: { status: 'warning', text: '已过期' },
  disabled: { status: 'error', text: '已禁用' },
}

const RISK_TAG_COLOR: Record<string, string> = {
  已禁用: 'red',
  登录过期: 'red',
  无登录态Cookie: 'red',
  Cookie已过期: 'orange',
  Cookie老化: 'gold',
  近期登录过期: 'orange',
  近期风控拦截: 'red',
  代理池不可用: 'volcano',
}

function healthColor(score: number): string {
  if (score >= 80) return '#52c41a'
  if (score >= 60) return '#faad14'
  return '#ff4d4f'
}

export default function AccountMatrix() {
  const [data, setData] = useState<AccountMatrixResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      setData(await authApi.getAccountMatrix())
    } catch (e) {
      setError(e instanceof Error ? e.message : '账号矩阵加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const columns: ColumnsType<AccountMatrixRow> = [
    {
      title: '账号',
      key: 'account',
      render: (_, row) => (
        <Space direction="vertical" size={0}>
          <Space size={4}>
            <Text strong>{row.custom_alias || row.nickname || row.user_id}</Text>
            {row.is_current && <Tag color="blue">当前</Tag>}
          </Space>
          <Text type="secondary" style={{ fontSize: 12 }}>{row.user_id}</Text>
        </Space>
      ),
    },
    {
      title: '在线状态',
      dataIndex: 'status',
      key: 'status',
      render: (status: string, row) => {
        const badge = STATUS_BADGE[status] ?? { status: 'default' as const, text: status }
        return (
          <Space direction="vertical" size={0}>
            <Badge status={badge.status} text={badge.text} />
            <Text type="secondary" style={{ fontSize: 12 }}>活跃 {formatRelative(row.last_active_at)}</Text>
          </Space>
        )
      },
    },
    {
      title: '健康分',
      key: 'health',
      sorter: (a, b) => a.health.score - b.health.score,
      render: (_, row) => (
        <Tooltip title="展开行查看各维度扣分原因">
          <Progress
            aria-label={`${row.nickname || row.user_id} 健康分`}
            type="dashboard"
            size={64}
            percent={row.health.score}
            strokeColor={healthColor(row.health.score)}
            format={(p) => <span data-testid={`health-score-${row.user_id}`}>{p}</span>}
          />
        </Tooltip>
      ),
    },
    {
      title: 'Cookie 年龄',
      key: 'cookie',
      render: (_, row) => (
        <Space direction="vertical" size={0}>
          <Text>{row.cookie.count ? formatAgeDays(row.cookie.age_days) : '无 Cookie'}</Text>
          {row.cookie.expired_count > 0 && (
            <Text type="danger" style={{ fontSize: 12 }}>{row.cookie.expired_count} 条已过期</Text>
          )}
        </Space>
      ),
    },
    {
      title: '最近成功',
      key: 'last_success',
      render: (_, row) => <Text>{formatRelative(row.last_success_at)}</Text>,
    },
    {
      title: '绑定任务',
      key: 'bound_tasks',
      render: (_, row) => (
        <Space size={4} wrap>
          {row.bound_tasks.length === 0 && <Text type="secondary">未绑定</Text>}
          {row.bound_tasks.slice(0, 3).map((t) => (
            <Link key={t.id} to={`/tasks/${t.id}`}><Tag icon={<LinkOutlined />}>{t.name}</Tag></Link>
          ))}
          {row.bound_tasks.length > 3 && <Text type="secondary">+{row.bound_tasks.length - 3}</Text>}
        </Space>
      ),
    },
    {
      title: '代理',
      key: 'proxy',
      render: (_, row) => (
        <Tooltip title={row.proxy.note}>
          {row.proxy.total === 0
            ? <Tag>直连</Tag>
            : <Tag color={row.proxy.active > 0 ? 'green' : 'red'}>可用 {row.proxy.active}/{row.proxy.total}</Tag>}
        </Tooltip>
      ),
    },
    {
      title: '风险标签',
      key: 'risk_tags',
      render: (_, row) => (
        <Space size={4} wrap>
          {row.risk_tags.length === 0 && <Tag color="green">无风险</Tag>}
          {row.risk_tags.map((tag) => (
            <Tag key={tag} color={RISK_TAG_COLOR[tag] ?? 'orange'}>{tag}</Tag>
          ))}
        </Space>
      ),
    },
  ]

  return (
    <>
    <Card
      title={<Space><SafetyCertificateOutlined />账号矩阵</Space>}
      extra={
        <Space>
          <Link to="/anticrawl"><Button size="small">风控中心</Button></Link>
          <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
        </Space>
      }
    >
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}
      {data && (
        <Row gutter={16} style={{ marginBottom: 16 }}>
          <Col span={6}><Statistic title="账号总数" value={data.summary.total} /></Col>
          <Col span={6}><Statistic title="在线账号" value={data.summary.online} valueStyle={{ color: '#52c41a' }} /></Col>
          <Col span={6}><Statistic title="过期/禁用" value={data.summary.expired + data.summary.disabled} valueStyle={{ color: '#faad14' }} /></Col>
          <Col span={6}>
            <Statistic
              title="能跑（健康分≥60）"
              value={data.summary.runnable}
              valueStyle={{ color: healthColor(data.summary.total ? (data.summary.runnable / data.summary.total) * 100 : 0) }}
            />
          </Col>
        </Row>
      )}
      <Table<AccountMatrixRow>
        rowKey="user_id"
        size="small"
        loading={loading}
        columns={columns}
        dataSource={data?.accounts ?? []}
        pagination={false}
        expandable={{
          expandedRowRender: (row) => (
            <Table
              size="small"
              rowKey="key"
              pagination={false}
              showHeader
              dataSource={row.health.reasons}
              columns={[
                { title: '维度', dataIndex: 'label', key: 'label' },
                {
                  title: '得分',
                  key: 'score',
                  render: (_: unknown, r: AccountMatrixRow['health']['reasons'][number]) => `${r.score}/${r.max}`,
                },
                { title: '原因', dataIndex: 'detail', key: 'detail' },
              ]}
            />
          ),
        }}
      />
    </Card>
    <DiagnosticsPanel />
    </>
  )
}
