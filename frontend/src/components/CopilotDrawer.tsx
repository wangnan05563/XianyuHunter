/**
 * FR-28 只读 AI 副驾抽屉（T06875）
 *
 * 与 Chatbot 页（任务助手链路）刻意分离：本抽屉只做只读问答，
 * 每条结论必须挂来源 chip（表名/范围/行数/查询时间），
 * degraded=true 时明示「AI 摘要不可用，以下为数据库直查结果」。
 */
import { useCallback, useState } from 'react'
import {
  App,
  Alert,
  Button,
  Collapse,
  Descriptions,
  Drawer,
  Empty,
  Input,
  Space,
  Table,
  Tag,
  Tooltip,
  Typography,
} from 'antd'
import { RobotOutlined, SendOutlined } from '@ant-design/icons'
import { copilotApi, type CopilotAnswer, type CopilotDetail, type CopilotSource } from '../api/copilot'
import { formatDateTime } from '../utils/timeFormat'

const { Text, Paragraph } = Typography

function formatCellValue(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'object') return JSON.stringify(v)
  if (typeof v === 'string') return v
  return String(v as number | boolean | bigint | symbol)
}

function formatDetailValue(value: unknown): string {
  if (Array.isArray(value)) return `${value.length} 条`
  if (value === null || value === undefined) return '—'
  if (typeof value === 'object') return JSON.stringify(value)
  if (typeof value === 'string') return value
  return String(value as number | boolean | bigint | symbol)
}

function SourceChip({ source }: { readonly source: CopilotSource }) {
  return (
    <Tooltip
      title={`表名：${source.table}｜范围：${source.scope}｜行数：${source.rows}｜查询时间：${formatDateTime(source.queried_at)}`}
    >
      <Tag
        data-testid={`copilot-source-${source.table}`}
        style={{ maxWidth: '100%', cursor: 'help' }}
      >
        {source.table} · {source.rows} 行
      </Tag>
    </Tooltip>
  )
}

function DetailTable({ data }: { readonly data: CopilotDetail }) {
  if (Array.isArray(data)) {
    if (!data.length) return <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="无明细行" />
    const columns = Object.keys(data[0]).map((key) => ({
      title: key,
      dataIndex: key,
      ellipsis: true,
      render: (v: unknown) => formatCellValue(v),
    }))
    return (
      <Table
        size="small"
        pagination={false}
        rowKey={(_, i) => String(i)}
        dataSource={data}
        columns={columns}
        scroll={{ x: 'max-content' }}
      />
    )
  }
  if (data && typeof data === 'object') {
    return (
      <Descriptions size="small" column={1} bordered>
        {Object.entries(data).map(([key, value]) => (
          <Descriptions.Item key={key} label={key}>
            {formatDetailValue(value)}
          </Descriptions.Item>
        ))}
      </Descriptions>
    )
  }
  return <Text type="secondary">{String(data)}</Text>
}

export default function CopilotDrawer({
  open,
  onClose,
}: {
  readonly open: boolean
  readonly onClose: () => void
}) {
  const { message } = App.useApp()
  const [question, setQuestion] = useState('')
  const [result, setResult] = useState<CopilotAnswer | null>(null)
  const [asking, setAsking] = useState(false)

  const ask = useCallback(async () => {
    const q = question.trim()
    if (!q) {
      message.warning('请输入问题')
      return
    }
    setAsking(true)
    try {
      setResult(await copilotApi.ask({ question: q }))
    } catch (e) {
      message.error(`副驾请求失败：${(e as Error).message}`)
    } finally {
      setAsking(false)
    }
  }, [message, question])

  return (
    <Drawer
      open={open}
      onClose={onClose}
      title={
        <Space>
          <RobotOutlined />
          <span>AI 副驾（只读）</span>
          <Tag>不发起任何写操作</Tag>
        </Space>
      }
      width={560}
      styles={{ body: { display: 'flex', flexDirection: 'column', gap: 12 } }}
      data-testid="copilot-drawer"
    >
      <Space.Compact style={{ width: '100%' }}>
        <Input
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onPressEnter={() => void ask()}
          placeholder="问点什么，例如：最近哪些商品降价了？"
          maxLength={500}
          aria-label="副驾问题"
        />
        <Button
          type="primary"
          icon={<SendOutlined />}
          loading={asking}
          onClick={() => void ask()}
        >
          提问
        </Button>
      </Space.Compact>

      {!result && !asking && (
        <Empty
          image={Empty.PRESENTED_IMAGE_SIMPLE}
          description="副驾只查询机会、价格、账号、执行四类只读数据"
        />
      )}

      {result && (
        <div data-testid="copilot-answer-block">
          {result.degraded && (
            <Alert
              type="warning"
              showIcon
              icon={<Tag color="orange" style={{ marginRight: 0 }}>降级</Tag>}
              style={{ marginBottom: 8 }}
              message="AI 摘要不可用，以下为数据库直查结果"
            />
          )}
          <Paragraph style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
            {result.answer}
          </Paragraph>
          <div
            data-testid="copilot-sources"
            style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}
          >
            {result.sources.length ? (
              result.sources.map((s, i) => <SourceChip key={`${s.table}-${i}`} source={s} />)
            ) : (
              <Text type="secondary">本次回答没有可追溯的数据来源</Text>
            )}
          </div>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {`工具：${result.tools_used.join('、') || '—'} · 耗时 ${result.latency_ms}ms`}
          </Text>
        </div>
      )}

      {result?.details && Object.keys(result.details).length > 0 && (
        <Collapse
          size="small"
          items={Object.entries(result.details).map(([tool, data]) => ({
            key: tool,
            label: `数据来源明细 · ${tool}`,
            children: <DetailTable data={data} />,
          }))}
        />
      )}
    </Drawer>
  )
}
