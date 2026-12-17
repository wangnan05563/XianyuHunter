// FR-11 演练 2.0：商品级五步报告面板（触发 → 轮询 → 展示 → 导出诊断包）
import { useEffect, useRef, useState } from 'react'
import { Card, Space, Steps, Tag, Typography } from 'antd'
import { DsButton } from '../../design-system'
import { rehearsalApi, type RehearsalReport, type RehearsalStep } from '../../api/rehearsal'

const { Text } = Typography

const STEP_STATUS_TO_ANTD = { passed: 'finish', failed: 'error', skipped: 'wait' } as const

function stepDescription(step: RehearsalStep) {
  return (
    <Space direction="vertical" size={0}>
      <Text type="secondary">
        {typeof step.duration_ms === 'number' ? `耗时 ${(step.duration_ms / 1000).toFixed(2)}s` : '耗时 -'}
        {step.screenshot ? ` · 脱敏截图 ${step.screenshot}` : ''}
      </Text>
      {step.detail && <Text>{step.detail}</Text>}
      {step.fail_reason && <Text type="danger">{step.fail_reason}</Text>}
    </Space>
  )
}

interface Props {
  readonly itemId: string
}

export default function RehearsalPanel({ itemId }: Props) {
  const [report, setReport] = useState<RehearsalReport | null>(null)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const poller = useRef<number | null>(null)

  useEffect(() => {
    let active = true
    setReport(null)
    setError(null)
    rehearsalApi.listByItem(itemId)
      .then((reports) => { if (active) setReport(reports[0] ?? null) })
      .catch(() => { /* 无历史报告不打扰 */ })
    return () => { active = false }
  }, [itemId])

  useEffect(() => () => { if (poller.current) globalThis.clearInterval(poller.current) }, [])

  const startRehearsal = async () => {
    setError(null)
    setRunning(true)
    try {
      const { report_id: reportId } = await rehearsalApi.triggerItem(itemId)
      const deadline = Date.now() + 120_000
      poller.current = globalThis.setInterval(async () => {
        try {
          const latest = await rehearsalApi.get(reportId)
          if (latest?.steps?.length) {
            setReport(latest)
            setRunning(false)
            if (poller.current) globalThis.clearInterval(poller.current)
            poller.current = null
          }
        } catch {
          if (Date.now() > deadline) {
            setRunning(false)
            setError('演练超时未出报告，请稍后在事件时间线查看')
            if (poller.current) globalThis.clearInterval(poller.current)
            poller.current = null
          }
        }
      }, 3000)
    } catch (e) {
      setRunning(false)
      const detail = (e as { response?: { data?: { detail?: { message?: string } } } })
        ?.response?.data?.detail
      setError(typeof detail === 'string' ? detail : (detail?.message ?? '演练触发失败'))
    }
  }

  return (
    <Card
      size="small"
      title="演练 2.0（确认支付前硬中止）"
      extra={(
        <Space>
          <DsButton size="small" type="primary" loading={running} onClick={startRehearsal}>
            发起演练
          </DsButton>
          {report && (
            <DsButton size="small" onClick={() => rehearsalApi.downloadBundle(report.report_id)}>
              导出诊断包
            </DsButton>
          )}
        </Space>
      )}
    >
      {error && <Text type="danger">{error}</Text>}
      {!report && !error && (
        <Text type="secondary">
          {running ? '演练执行中：采集→去重→评估→决策→执行（浏览器链路到订单确认页）…' : '暂无演练记录，点击「发起演练」执行完整链路。'}
        </Text>
      )}
      {report && (
        <Space direction="vertical" style={{ width: '100%' }} size={4}>
          <Space wrap size={4}>
            {report.guarantees.map((g) => <Tag color="green" key={g}>{g}</Tag>)}
            <Text type="secondary">{report.generated_at} · {report.hard_stop_point}</Text>
          </Space>
          <Steps
            direction="vertical"
            size="small"
            current={report.steps.length - 1}
            items={report.steps.map((step) => ({
              title: step.label,
              status: STEP_STATUS_TO_ANTD[step.status] ?? 'wait',
              description: stepDescription(step),
            }))}
          />
        </Space>
      )}
    </Card>
  )
}
