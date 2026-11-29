import { useEffect, useMemo, useState } from 'react'
import {
  App,
  Alert,
  Button,
  Card,
  Input,
  Space,
  Spin,
  Switch,
  Tag,
  Typography,
} from 'antd'
import { ReloadOutlined, SafetyCertificateOutlined } from '@ant-design/icons'
import { useGlobalPause } from '../../contexts/GlobalPauseContext'
import { formatDateTime } from '../../utils/timeFormat'
import type { RiskPauseChange, RiskScope } from '../../api'

const { Text } = Typography

const SCOPE_DESCRIPTIONS: Record<RiskScope, string> = {
  collect: '停止发起新的搜索/采集请求，任务点启动也会被拦住。',
  evaluate: '停止进入详情抓取与 AI 评估；搜索到的新条目本轮不落库。',
  execute: '停止新的下单/出价；已提交到平台的订单保持原状态。',
}

type ScopeDraft = Record<RiskScope, boolean>

const EMPTY_DRAFT: ScopeDraft = { collect: false, evaluate: false, execute: false }

/**
 * 账号与风控页的全局暂停面板（FR-05）
 *
 * 为什么恢复用二次确认、暂停不用：
 * - 暂停是收紧动作，立即生效符合安全直觉；
 * - 恢复会重新放行采集/评估/下单，误触可能把熔断中的账号再次暴露给平台，
 *   所以必须让用户看清将恢复哪几条链路再执行。
 */
export default function GlobalPausePanel() {
  const { message, modal } = App.useApp()
  const { status, loading, error, refresh, applyChanges } = useGlobalPause()
  const [draft, setDraft] = useState<ScopeDraft>(EMPTY_DRAFT)
  const [reason, setReason] = useState('')
  const [dirty, setDirty] = useState(false)
  const [applying, setApplying] = useState(false)

  useEffect(() => {
    if (!status || dirty) return
    setDraft({
      collect: Boolean(status.scopes.find((s) => s.scope === 'collect')?.paused),
      evaluate: Boolean(status.scopes.find((s) => s.scope === 'evaluate')?.paused),
      execute: Boolean(status.scopes.find((s) => s.scope === 'execute')?.paused),
    })
  }, [status, dirty])

  const changes = useMemo<RiskPauseChange[]>(() => {
    if (!status) return []
    return status.scopes
      .filter((item) => draft[item.scope] !== item.paused)
      .map((item) => ({ scope: item.scope, paused: draft[item.scope] }))
  }, [draft, status])

  const hasResume = changes.some((change) => !change.paused)
  const hasPause = changes.some((change) => change.paused)

  const apply = async (confirm: boolean) => {
    if (!changes.length) {
      message.info('没有需要应用的变更')
      return
    }
    if (hasPause && !reason.trim()) {
      message.warning('暂停必须填写原因，便于事后审计')
      return
    }
    setApplying(true)
    try {
      const result = await applyChanges(changes, reason, confirm)
      if (result.status === 'confirmation_required') {
        message.warning(result.message)
        return
      }
      message.success('全局暂停状态已更新')
      setDirty(false)
      setReason('')
      await refresh()
      // 等下一轮 status 回写后，effect 会把 draft 同步到服务端状态
      setDirty(false)
    } catch (err) {
      message.error(err instanceof Error ? err.message : '全局暂停状态更新失败')
    } finally {
      setApplying(false)
    }
  }

  const onClickApply = () => {
    if (!changes.length) {
      message.info('没有需要应用的变更')
      return
    }
    if (hasPause && !reason.trim()) {
      message.warning('暂停必须填写原因，便于事后审计')
      return
    }
    if (!hasResume) {
      void apply(false)
      return
    }
    const resumeLabels = changes
      .filter((change) => !change.paused)
      .map((change) => status?.scopes.find((s) => s.scope === change.scope)?.label ?? change.scope)
      .join('、')
    modal.confirm({
      title: '确认恢复全局运行？',
      content: `将恢复：${resumeLabels}。恢复后任务可能立即重新发起采集/评估或下单，请确认平台账号处于可运行状态。`,
      okText: '确认恢复',
      cancelText: '再检查一下',
      onOk: () => apply(true),
    })
  }

  if (!status) {
    return (
      <Card size="small" style={{ marginBottom: 16 }} data-testid="global-pause-panel">
        <Space>
          <Spin size="small" />
          <Text type="secondary">{loading ? '正在读取全局暂停状态…' : '全局暂停状态暂不可用'}</Text>
          {error && <Text type="danger">{error}</Text>}
        </Space>
      </Card>
    )
  }

  return (
    <Card
      size="small"
      data-testid="global-pause-panel"
      style={{ marginBottom: 16 }}
      title={
        <Space wrap>
          <SafetyCertificateOutlined />
          <span>全局暂停</span>
          <Tag color={status.any_paused ? 'warning' : 'success'}>{status.summary}</Tag>
        </Space>
      }
      extra={
        <Button
          size="small"
          icon={<ReloadOutlined />}
          loading={loading}
          onClick={() => { void refresh() }}
        >
          刷新状态
        </Button>
      }
    >
      <Alert
        type={status.any_paused ? 'warning' : 'info'}
        showIcon
        style={{ marginBottom: 12 }}
        message="采集、评估、执行可分别暂停，三处状态与顶栏保持同步"
        description="已提交到平台的订单不会被伪装取消；执行暂停只阻止新的下单尝试。"
      />

      <Space direction="vertical" size={10} style={{ width: '100%' }}>
        {status.scopes.map((item) => (
          <div
            key={item.scope}
            style={{
              display: 'flex',
              alignItems: 'flex-start',
              justifyContent: 'space-between',
              gap: 16,
              padding: '8px 0',
              borderBottom: '1px solid var(--xh-border-color)',
            }}
          >
            <div style={{ minWidth: 0 }}>
              <Space size={6} wrap>
                <Text strong>{item.label}</Text>
                {item.paused && <Tag color="warning">已暂停</Tag>}
              </Space>
              <div style={{ marginTop: 2 }}>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {SCOPE_DESCRIPTIONS[item.scope]}
                </Text>
              </div>
              {item.paused && item.reason && (
                <div style={{ marginTop: 2 }}>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    原因：{item.reason}
                    {item.updated_at ? ` · ${formatDateTime(item.updated_at)}` : ''}
                  </Text>
                </div>
              )}
            </div>
            <Switch
              checked={draft[item.scope]}
              aria-label={`${item.label}全局暂停`}
              onChange={(checked) => {
                setDirty(true)
                setDraft((prev) => ({ ...prev, [item.scope]: checked }))
              }}
            />
          </div>
        ))}

        <div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            暂停原因（暂停时必填，恢复时可留空）
          </Text>
          <Input.TextArea
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="例如：平台风控告警，暂停采集与下单排查"
            maxLength={200}
            autoSize={{ minRows: 1, maxRows: 3 }}
            style={{ marginTop: 4 }}
          />
        </div>

        <Space wrap>
          <Button
            type="primary"
            onClick={onClickApply}
            loading={applying}
            disabled={!changes.length}
          >
            应用变更
          </Button>
          {hasResume && <Text type="secondary">恢复需要二次确认</Text>}
          {changes.length > 0 && (
            <Text type="secondary">{changes.length} 项待应用</Text>
          )}
        </Space>
      </Space>
    </Card>
  )
}
