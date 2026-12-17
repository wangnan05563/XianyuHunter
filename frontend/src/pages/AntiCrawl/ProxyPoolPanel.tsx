/**
 * FR-18 代理池健康与限速面板（T06867）
 *
 * 三块内容对应后端 /api/v3/proxy-pool 的三组端点：
 * - 池状态统计 + 可用性探测（/status）
 * - 冷却表：单条/全部重置（/cooldowns、/cooldown/reset）
 * - 每域 QPS 规则：行内编辑热更新，保存后 GET 回读（/limits）
 *
 * 重置全部冷却属于放宽动作（会把仍处于故障期的代理立即放回轮转池），
 * 与全局暂停恢复同理需要二次确认；单条重置影响面小，直接执行。
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  App,
  Button,
  Card,
  Empty,
  InputNumber,
  Space,
  Spin,
  Table,
  Tag,
  Typography,
} from 'antd'
import {
  MedicineBoxOutlined,
  ReloadOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons'
import {
  proxyPoolApi,
  type DomainLimitRule,
  type ProxyCooldownItem,
  type ProxyPoolStats,
  type ProxyPoolStatus,
} from '../../api/proxyPool'

const { Text } = Typography

const COOLDOWN_POLL_MS = 15000

interface LimitRow {
  host: string
  rule: DomainLimitRule
  draft: DomainLimitRule
  dirty: boolean
  bucketNextInSec: number | null
}

function buildRows(
  rules: Record<string, DomainLimitRule>,
  buckets: Record<string, { next_in_sec?: number }>,
  drafts: Record<string, Partial<DomainLimitRule>>,
): LimitRow[] {
  return Object.entries(rules).map(([host, rule]) => {
    const draft = { ...rule, ...drafts[host] }
    return {
      host,
      rule,
      draft,
      dirty: JSON.stringify(draft) !== JSON.stringify(rule),
      bucketNextInSec: buckets[host]?.next_in_sec ?? null,
    }
  })
}

export default function ProxyPoolPanel() {
  const { message, modal } = App.useApp()
  const [status, setStatus] = useState<ProxyPoolStatus | null>(null)
  const [cooldowns, setCooldowns] = useState<ProxyCooldownItem[]>([])
  const [rules, setRules] = useState<Record<string, DomainLimitRule>>({})
  const [buckets, setBuckets] = useState<Record<string, { next_in_sec?: number }>>({})
  const [drafts, setDrafts] = useState<Record<string, Partial<DomainLimitRule>>>({})
  const [loading, setLoading] = useState(false)
  const [healthChecking, setHealthChecking] = useState(false)
  const [savingHost, setSavingHost] = useState<string | null>(null)
  const pollRef = useRef<number | null>(null)

  const reload = useCallback(async () => {
    setLoading(true)
    try {
      const [st, cd, lm] = await Promise.all([
        proxyPoolApi.getStatus(),
        proxyPoolApi.getCooldowns(),
        proxyPoolApi.getLimits(),
      ])
      setStatus(st)
      setCooldowns(cd.items)
      setRules(lm.rules)
      setBuckets(lm.buckets)
      setDrafts({})
    } catch (e) {
      message.error(`代理池状态读取失败：${(e as Error).message}`)
    } finally {
      setLoading(false)
    }
  }, [message])

  const reloadCooldowns = useCallback(async () => {
    try {
      const [st, cd] = await Promise.all([
        proxyPoolApi.getStatus(),
        proxyPoolApi.getCooldowns(),
      ])
      setStatus(st)
      setCooldowns(cd.items)
    } catch {
      // 静默：后台轮询失败不打扰，手动刷新会显式报错
    }
  }, [])

  useEffect(() => {
    void reload()
  }, [reload])

  useEffect(() => {
    if (!cooldowns.length) return
    pollRef.current = globalThis.setInterval(() => void reloadCooldowns(), COOLDOWN_POLL_MS)
    return () => {
      if (pollRef.current) globalThis.clearInterval(pollRef.current)
    }
  }, [cooldowns.length, reloadCooldowns])

  const resetOne = async (proxyId: number) => {
    try {
      const res = await proxyPoolApi.resetCooldown(proxyId)
      message.success(`已重置代理 #${proxyId} 冷却（清理 ${res.cleared} 项）`)
      await reloadCooldowns()
    } catch (e) {
      message.error(`重置失败：${(e as Error).message}`)
    }
  }

  const resetAll = () => {
    modal.confirm({
      title: '清空全部代理冷却？',
      content: '仍处于故障期的代理会立即回到轮转池，可能再次撞风控。建议先跑一次健康检查确认代理可用。',
      okText: '确认清空',
      cancelText: '再检查一下',
      onOk: async () => {
        try {
          const res = await proxyPoolApi.resetCooldown(null)
          message.success(`已清空全部冷却（清理 ${res.cleared} 项）`)
          await reloadCooldowns()
        } catch (e) {
          message.error(`清空失败：${(e as Error).message}`)
        }
      },
    })
  }

  const runHealthCheck = async () => {
    setHealthChecking(true)
    try {
      const res = await proxyPoolApi.triggerHealth({ scope: 'all' })
      const healthy = res.results.filter((r) => r.healthy).length
      message.success(`健康检查完成：${healthy}/${res.results.length} 个代理可用`)
      await reloadCooldowns()
    } catch (e) {
      message.error(`健康检查失败：${(e as Error).message}`)
    } finally {
      setHealthChecking(false)
    }
  }

  const saveLimit = async (row: LimitRow) => {
    setSavingHost(row.host)
    try {
      await proxyPoolApi.updateLimit({ host: row.host, ...row.draft })
      const lm = await proxyPoolApi.getLimits()
      setRules(lm.rules)
      setBuckets(lm.buckets)
      setDrafts((prev) => {
        const next = { ...prev }
        delete next[row.host]
        return next
      })
      message.success(`${row.host} 限速规则已热更新并回读确认`)
    } catch (e) {
      message.error(`更新失败：${(e as Error).message}`)
    } finally {
      setSavingHost(null)
    }
  }

  const editDraft = (host: string, patch: Partial<DomainLimitRule>) => {
    setDrafts((prev) => ({ ...prev, [host]: { ...prev[host], ...patch } }))
  }

  if (!status) {
    return (
      <Card size="small" style={{ marginBottom: 16 }} data-testid="proxy-pool-panel">
        <Space>
          <Spin size="small" />
          <Text type="secondary">正在读取代理池状态…</Text>
        </Space>
      </Card>
    )
  }

  const stats: ProxyPoolStats = status.stats

  return (
    <Card
      size="small"
      data-testid="proxy-pool-panel"
      style={{ marginBottom: 16 }}
      title={
        <Space wrap>
          <MedicineBoxOutlined />
          <span>代理池与限速</span>
          <Tag color={status.probe.available ? 'success' : 'error'}>
            {status.probe.available ? '可取代理' : `不可用：${status.probe.reason}`}
          </Tag>
        </Space>
      }
      extra={
        <Space wrap>
          <Button
            size="small"
            icon={<MedicineBoxOutlined />}
            loading={healthChecking}
            onClick={() => void runHealthCheck()}
          >
            健康检查
          </Button>
          <Button
            size="small"
            icon={<ReloadOutlined />}
            loading={loading}
            onClick={() => void reload()}
          >
            刷新
          </Button>
        </Space>
      }
    >
      <div
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          gap: '6px 18px',
          marginBottom: 12,
          fontSize: 13,
        }}
      >
        {([
          ['代理总数', stats.total],
          ['活跃', stats.active],
          ['禁用', stats.disabled],
          ['冷却中', stats.cooled],
          ['可调度', stats.available_for_acquire],
          [
            '平均延迟',
            stats.avg_latency_ms == null ? '—' : `${Math.round(stats.avg_latency_ms)}ms`,
          ],
          ['失败阈值', stats.fail_threshold],
        ] as Array<[string, React.ReactNode]>).map(([label, value]) => (
          <span key={label} data-testid={`pool-stat-${label}`}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {label}
            </Text>
            <Text strong style={{ marginLeft: 6 }}>
              {value}
            </Text>
          </span>
        ))}
      </div>

      <div style={{ marginBottom: 12 }}>
        <Space wrap style={{ marginBottom: 6 }}>
          <Text strong style={{ fontSize: 13 }}>
            冷却中的代理
          </Text>
          {cooldowns.length > 0 && (
            <Button size="small" danger onClick={resetAll}>
              全部重置
            </Button>
          )}
        </Space>
        {cooldowns.length ? (
          <Table<ProxyCooldownItem>
            size="small"
            pagination={false}
            rowKey="proxy_id"
            dataSource={cooldowns}
            scroll={{ x: 'max-content' }}
            columns={[
              { title: '代理ID', dataIndex: 'proxy_id', width: 90 },
              {
                title: '剩余冷却',
                dataIndex: 'remaining_sec',
                render: (sec: number) => <Tag color="warning">{sec}s</Tag>,
              },
              {
                title: '操作',
                render: (_: unknown, row) => (
                  <Button
                    size="small"
                    icon={<ThunderboltOutlined />}
                    aria-label={`重置代理 ${row.proxy_id} 冷却`}
                    onClick={() => void resetOne(row.proxy_id)}
                  >
                    重置
                  </Button>
                ),
              },
            ]}
          />
        ) : (
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前没有冷却中的代理" />
        )}
      </div>

      <Text strong style={{ fontSize: 13 }}>
        每域限速规则（QPS）
      </Text>
      <Table<LimitRow>
        size="small"
        style={{ marginTop: 6 }}
        pagination={false}
        rowKey="host"
        dataSource={buildRows(rules, buckets, drafts)}
        scroll={{ x: 'max-content' }}
        locale={{ emptyText: <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无域名限速规则" /> }}
        columns={[
          {
            title: '域名',
            dataIndex: 'host',
            render: (host: string, row) => (
              <Space size={6} wrap>
                <Text strong>{host}</Text>
                {row.bucketNextInSec != null && row.bucketNextInSec > 0 && (
                  <Tag>下个令牌 {row.bucketNextInSec.toFixed(2)}s</Tag>
                )}
              </Space>
            ),
          },
          {
            title: 'QPS',
            render: (_: unknown, row) => (
              <InputNumber
                size="small"
                min={0.1}
                max={100}
                step={0.1}
                value={row.draft.qps}
                onChange={(v) => v != null && editDraft(row.host, { qps: v })}
                style={{ width: 88 }}
                aria-label={`${row.host} QPS`}
              />
            ),
          },
          {
            title: '抖动比',
            render: (_: unknown, row) => (
              <InputNumber
                size="small"
                min={0}
                max={1}
                step={0.05}
                value={row.draft.jitter_ratio}
                onChange={(v) => v != null && editDraft(row.host, { jitter_ratio: v })}
                style={{ width: 80 }}
                aria-label={`${row.host} 抖动比`}
              />
            ),
          },
          {
            title: '排队上限',
            render: (_: unknown, row) => (
              <InputNumber
                size="small"
                min={1}
                max={1024}
                step={1}
                value={row.draft.max_queue}
                onChange={(v) => v != null && editDraft(row.host, { max_queue: v })}
                style={{ width: 88 }}
                aria-label={`${row.host} 排队上限`}
              />
            ),
          },
          {
            title: '操作',
            render: (_: unknown, row) =>
              row.dirty ? (
                <Button
                  size="small"
                  type="primary"
                  loading={savingHost === row.host}
                  onClick={() => void saveLimit(row)}
                >
                  保存
                </Button>
              ) : (
                <Text type="secondary">—</Text>
              ),
          },
        ]}
      />
    </Card>
  )
}
