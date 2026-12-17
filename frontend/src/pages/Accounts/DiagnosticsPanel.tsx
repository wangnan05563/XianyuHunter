/** FR-16 统一诊断与自愈面板（T06793）
 *
 * 挂在账号矩阵页：聚合多档案 freshness；可自愈的先自愈（步骤+结果可见）；
 * 不可自愈的给下一步；自愈过程可在「审计历史」回溯。
 */
import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Badge, Button, Card, Collapse, Space, Table, Tag, Tooltip, Typography,
} from 'antd'
import {
  AuditOutlined, BugOutlined, ClockCircleOutlined, ReloadOutlined,
  SafetyCertificateOutlined, ThunderboltOutlined,
} from '@ant-design/icons'
import type { ColumnsType } from 'antd/es/table'
import {
  diagnosticsApi,
  type DiagHistoryRun,
  type DiagIssue,
  type DiagProfilesResult,
  type DiagRunResult,
  type DiagStep,
} from '../../api/diagnostics'
import { DIAG_STEP_STATUS } from '../../constants/diagnostics'

const { Text } = Typography

const SEVERITY_TAG: Record<DiagIssue['severity'], { color: string; label: string }> = {
  critical: { color: 'error', label: '阻断' },
  warning: { color: 'warning', label: '注意' },
  info: { color: 'default', label: '提示' },
}

const PROFILE_LABELS: Record<string, string> = {
  file: 'CookieStore 档案',
  db: '数据库档案',
  session: '登录会话',
  layers: '浏览器 Cookie 层',
}

function fmtAge(sec: number | null | undefined): string {
  if (sec === null || sec === undefined) return '无记录'
  if (sec < 60) return `${Math.round(sec)} 秒前`
  if (sec < 3600) return `${Math.round(sec / 60)} 分钟前`
  if (sec < 86400) return `${(sec / 3600).toFixed(1)} 小时前`
  return `${(sec / 86400).toFixed(1)} 天前`
}

function profileFreshness(view: DiagProfilesResult['profiles']): { key: string; label: string; age: string; ok: boolean; note: string }[] {
  let fileAge = '不存在'
  if (view.file.exists) {
    fileAge = view.file.mtime ? fmtAge((Date.now() - new Date(view.file.mtime).getTime()) / 1000) : '读取失败'
  }
  let fileNote = '从未生成 JSON 档案'
  if (view.file.exists) {
    fileNote = view.file.missing_key.length
      ? `缺关键 Cookie：${view.file.missing_key.join('、')}`
      : `${view.file.count} 条 Cookie，关键项齐全`
  }
  return [
    {
      key: 'file',
      label: PROFILE_LABELS.file,
      age: fileAge,
      ok: view.file.exists && !view.file.error && view.file.missing_key.length === 0,
      note: fileNote,
    },
    {
      key: 'db',
      label: PROFILE_LABELS.db,
      age: fmtAge(view.db.latest_age_sec),
      ok: view.db.count > 0 && view.db.missing_key.length === 0,
      note: view.db.count === 0 ? '库内无 Cookie 记录' : `${view.db.count} 条记录`,
    },
    {
      key: 'session',
      label: PROFILE_LABELS.session,
      age: fmtAge(view.session.last_active_age_sec),
      ok: view.session.exists && view.session.status === 'active',
      note: view.session.exists ? `状态：${view.session.status ?? '未知'}` : '账号不在册',
    },
    {
      key: 'layers',
      label: PROFILE_LABELS.layers,
      age: view.layers === null ? '不可得' : '实时',
      ok: Boolean(view.layers?.every((l) => l.valid !== false)),
      note: view.layers === null ? '未启动采集会话' : `${view.layers.length} 层状态`,
    },
  ]
}

function stepBadgeStatus(status: DiagStep['status']): 'success' | 'error' | 'default' {
  if (status === 'passed') return 'success'
  if (status === 'failed') return 'error'
  return 'default'
}

function stepStatusText(status: DiagStep['status']): string {
  if (status === 'passed') return '成功'
  if (status === 'failed') return '失败'
  return '未执行'
}

function stepStatusColor(status: string): string {
  if (status === DIAG_STEP_STATUS.PASSED) return 'success'
  if (status === DIAG_STEP_STATUS.FAILED) return 'error'
  return 'default'
}

const stepColumns: ColumnsType<DiagStep> = [
  { title: '步骤', dataIndex: 'label', width: 160 },
  {
    title: '结果',
    dataIndex: 'status',
    width: 90,
    render: (s: DiagStep['status']) => (
      <Badge status={stepBadgeStatus(s)} text={stepStatusText(s)} />
    ),
  },
  { title: '说明', dataIndex: 'detail' },
  { title: '耗时', dataIndex: 'duration_ms', width: 90, render: (v: number) => `${v} ms` },
]

export default function DiagnosticsPanel() {
  const [profiles, setProfiles] = useState<DiagProfilesResult | null>(null)
  const [report, setReport] = useState<DiagRunResult | null>(null)
  const [history, setHistory] = useState<DiagHistoryRun[]>([])
  const [loading, setLoading] = useState(false)
  const [healing, setHealing] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const [p, h] = await Promise.all([diagnosticsApi.getProfiles(), diagnosticsApi.getHistory(5)])
      setProfiles(p)
      setHistory(h.runs)
    } catch (e) {
      setError(e instanceof Error ? e.message : '诊断数据加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void load() }, [load])

  const run = async (heal: boolean) => {
    if (heal) setHealing(true); else setLoading(true)
    setError(null)
    try {
      const r = await diagnosticsApi.run(heal)
      setReport(r)
      const h = await diagnosticsApi.getHistory(5)
      setHistory(h.runs)
    } catch (e) {
      setError(e instanceof Error ? e.message : '诊断执行失败')
    } finally {
      setHealing(false)
      setLoading(false)
    }
  }

  const issues: DiagIssue[] = (report ?? profiles)?.issues ?? []
  const freshness = profiles ? profileFreshness(profiles.profiles) : []

  return (
    <Card
      title={<Space><BugOutlined />统一诊断与自愈</Space>}
      style={{ marginTop: 16 }}
      extra={
        <Space>
          <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>重新检测</Button>
          <Button size="small" loading={loading} onClick={() => void run(false)}>只诊断</Button>
          <Tooltip title="按低成本→高成本执行自愈；每步只跑一次，失败不静默重试">
            <Button size="small" type="primary" icon={<ThunderboltOutlined />} loading={healing} onClick={() => void run(true)}>
              诊断并自愈
            </Button>
          </Tooltip>
        </Space>
      }
    >
      {error && <Alert type="error" showIcon message={error} style={{ marginBottom: 12 }} />}

      {profiles && (
        <Space size="large" wrap style={{ marginBottom: 12 }}>
          {freshness.map((p) => (
            <Tooltip key={p.key} title={p.note}>
              <Tag icon={<ClockCircleOutlined />} color={p.ok ? 'success' : 'error'}>
                {`${p.label}：${p.age}`}
              </Tag>
            </Tooltip>
          ))}
          <Text type="secondary">{`诊断账号：${profiles.user_id}`}</Text>
        </Space>
      )}

      {issues.length > 0 && (
        <Space direction="vertical" size={4} style={{ width: '100%', marginBottom: 12 }}>
          {issues.map((i) => (
            <Space key={`${i.profile}-${i.code}`} size={6}>
              <Tag color={SEVERITY_TAG[i.severity].color}>{SEVERITY_TAG[i.severity].label}</Tag>
              <Text>{i.reason}</Text>
              {i.self_healable
                ? <Tag icon={<ThunderboltOutlined />} color="processing">可自愈</Tag>
                : <Text type="secondary">下一步：{i.next_step}</Text>}
            </Space>
          ))}
        </Space>
      )}
      {!loading && issues.length === 0 && profiles && (
        <Alert type="success" showIcon icon={<SafetyCertificateOutlined />} message="未发现问题，会话档案健康" style={{ marginBottom: 12 }} />
      )}

      {report && report.steps.length > 0 && (
        <>
          <Text strong style={{ display: 'block', margin: '8px 0' }}>自愈步骤（本次）</Text>
          <Table<DiagStep> rowKey="step" size="small" pagination={false} columns={stepColumns} dataSource={report.steps} />
          {report.next_steps.length > 0 && (
            <Alert
              style={{ marginTop: 12 }} type="warning" showIcon
              message="需要你的下一步"
              description={<ul style={{ margin: 0, paddingLeft: 18 }}>{report.next_steps.map((s) => <li key={s}>{s}</li>)}</ul>}
            />
          )}
        </>
      )}

      {history.length > 0 && (
        <Collapse
          ghost
          style={{ marginTop: 12 }}
          items={[{
            key: 'history',
            label: <Space><AuditOutlined />{`自愈审计历史（近 ${history.length} 次）`}</Space>,
            children: (
              <Space direction="vertical" size={6} style={{ width: '100%' }}>
                {history.map((h, idx) => (
                  <Space key={`${h.generated_at}-${idx}`} size={8} wrap>
                    <Text type="secondary">{h.generated_at?.slice(0, 19).replace('T', ' ')}</Text>
                    <Tag color={h.heal ? 'blue' : 'default'}>{h.heal ? '自愈' : '只读'}</Tag>
                    <Text>{h.summary?.issue_count ?? 0} 项问题</Text>
                    {(h.steps ?? []).map((s) => (
                      <Tag key={s.step} color={stepStatusColor(s.status)}>
                        {s.step}：{s.status}
                      </Tag>
                    ))}
                  </Space>
                ))}
              </Space>
            ),
          }]}
        />
      )}
    </Card>
  )
}
