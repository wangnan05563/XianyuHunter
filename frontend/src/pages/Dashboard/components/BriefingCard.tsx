import { useCallback, useEffect, useState } from 'react'
import { Alert, Button, Card, Col, Empty, Row, Skeleton, Space, Statistic, Tag, Typography, message } from 'antd'
import { DownloadOutlined, ReloadOutlined, RightOutlined } from '@ant-design/icons'
import { useNavigate } from 'react-router-dom'
import { briefingApi, type BriefingToday } from '@/api'
import { TipButton } from '@/components/TipButton'

const { Text, Title } = Typography

function money(value: number): string {
  return `¥${Number(value || 0).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}`
}

/**
 * FR-01 今日简报：总览首屏聚合卡。
 *
 * 为什么独立于既有 KPI 区块：简报口径是「今天先看什么」的决策摘要，
 * KPI 是趋势指标；两者混排会让首屏重新变成数字堆叠。
 */
export default function BriefingCard() {
  const navigate = useNavigate()
  const [data, setData] = useState<BriefingToday | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [exporting, setExporting] = useState(false)

  const load = useCallback(() => {
    setLoading(true)
    briefingApi.today()
      .then((res) => { setData(res); setError(null) })
      .catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)))
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => { load() }, [load])

  const handleExport = useCallback(async () => {
    setExporting(true)
    try {
      const { blob, filename } = await briefingApi.exportMarkdown()
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = filename || `xianyu-briefing-${data?.date || 'today'}.md`
      document.body.appendChild(a)
      a.click()
      a.remove()
      URL.revokeObjectURL(url)
      message.success('简报已导出')
    } catch (err: unknown) {
      message.error(`导出失败：${err instanceof Error ? err.message : String(err)}`)
    } finally {
      setExporting(false)
    }
  }, [data?.date])

  const metrics = data?.metrics
  const items = [
    { key: 'new', label: '新增机会', value: metrics?.new_opportunities ?? 0 },
    { key: 'pending', label: '待决策', value: metrics?.pending_decisions ?? 0 },
    { key: 'executed', label: '已执行', value: metrics?.executed_today ?? 0 },
    { key: 'risk', label: '风险拦截', value: metrics?.risk_blocked_today ?? 0 },
    { key: 'savings', label: '预计可省', value: metrics?.estimated_savings ?? 0, money: true },
  ]

  return (
    <Card
      data-testid="briefing-card"
      style={{ marginBottom: 16 }}
      title={(
        <Space>
          <span>今日简报</span>
          {data?.date && <Tag>{data.date}</Tag>}
        </Space>
      )}
      extra={(
        <Space>
          <TipButton
            size="small"
            icon={<ReloadOutlined />}
            onClick={load}
            tip="重新聚合今日机会、执行与风险数据"
          >
            刷新
          </TipButton>
          <Button
            size="small"
            type="primary"
            icon={<DownloadOutlined />}
            loading={exporting}
            disabled={!data}
            onClick={handleExport}
          >
            导出简报
          </Button>
        </Space>
      )}
    >
      {error ? (
        <Alert
          type="error"
          showIcon
          message="今日简报加载失败"
          description={error}
          action={<Button size="small" onClick={load}>重试</Button>}
        />
      ) : loading && !data ? (
        <Skeleton active paragraph={{ rows: 3 }} />
      ) : data ? (
        <>
          <Title level={4} style={{ marginTop: 0 }} data-testid="briefing-headline">
            {data.headline}
          </Title>
          <Row gutter={[12, 12]}>
            {items.map((item) => (
              <Col key={item.key} xs={12} sm={8} md={8} lg={4} xl={4}>
                <Card size="small" data-testid={`briefing-metric-${item.key}`}>
                  <Statistic
                    title={item.label}
                    value={item.value}
                    precision={item.money ? 2 : 0}
                    prefix={item.money ? '¥' : undefined}
                    valueStyle={item.key === 'risk' && item.value > 0 ? { color: '#cf1322' } : undefined}
                  />
                </Card>
              </Col>
            ))}
          </Row>

          {data.empty ? (
            <Empty
              style={{ marginTop: 16 }}
              description={(
                <Space direction="vertical" size={2}>
                  <Text strong>{data.empty_state?.title || '今天还没有机会数据'}</Text>
                  <Text type="secondary">{data.empty_state?.description}</Text>
                </Space>
              )}
            >
              <Button type="primary" onClick={() => navigate(data.empty_state?.action.route || '/tasks')}>
                {data.empty_state?.action.label || '去建第一个任务'}
              </Button>
            </Empty>
          ) : (
            <div style={{ marginTop: 16 }} data-testid="briefing-recommended">
              <Text strong>建议优先处理</Text>
              {data.recommended.length === 0 ? (
                <Text type="secondary" style={{ marginLeft: 8 }}>暂无建议项</Text>
              ) : (
                <div style={{ marginTop: 8 }}>
                  {data.recommended.map((item) => (
                    <div
                      key={item.item_id}
                      role="button"
                      tabIndex={0}
                      onClick={() => navigate(`/opportunities?item_id=${encodeURIComponent(item.item_id)}`)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault()
                          navigate(`/opportunities?item_id=${encodeURIComponent(item.item_id)}`)
                        }
                      }}
                      style={{
                        display: 'flex', alignItems: 'center', gap: 12,
                        padding: '8px 0', borderBottom: '1px solid #f0f0f0', cursor: 'pointer',
                      }}
                    >
                      <Text strong style={{ flex: 1, minWidth: 0 }} ellipsis>{item.title}</Text>
                      <Text>当前 {money(item.price)}</Text>
                      <Text type="secondary">目标 {money(item.target_price ?? 0)}</Text>
                      <Tag color="green">可省 {money(item.estimated_saving)}</Tag>
                      <Tag color="blue">评分 {item.score}</Tag>
                      <RightOutlined />
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </>
      ) : null}
    </Card>
  )
}
