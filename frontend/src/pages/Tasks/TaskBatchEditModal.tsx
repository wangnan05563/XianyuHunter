import { useMemo, useState } from 'react'
import { Alert, Button, Collapse, Empty, Form, Input, InputNumber, Modal, Select, Space, Switch, Table, Tabs, Tag, Typography, message } from 'antd'
import { ArrowLeftOutlined, CheckOutlined, EyeOutlined } from '@ant-design/icons'
import { taskApi } from '../../api'
import type { BatchEditPreview, BatchFieldChange, TaskBatchUpdate } from '../../api/task'
import { TASK_MODE, TASK_MODE_LABELS } from '../../constants/taskStatus'

interface Props {
  readonly taskIds: string[]
  readonly onApplied: () => void
  readonly onCancel: () => void
}

const CONFIG_FIELDS = ['search_config', 'price_config', 'eval_config'] as const
const SEARCH_FILTER_OPTIONS = [
  { value: 'personal_idle', label: '个人闲置' },
  { value: 'verified', label: '已验货' },
  { value: 'account_guarantee', label: '账号保障' },
  { value: 'free_shipping', label: '包邮' },
  { value: 'super_shop', label: '超级店铺' },
  { value: 'brand_new', label: '全新' },
  { value: 'strict_select', label: '严选' },
  { value: 'resale', label: '转卖' },
]

const displayValue = (value: unknown): string => {
  if (value === null || value === undefined || value === '') return '—'
  return typeof value === 'string' ? value : JSON.stringify(value)
}

function parseUpdates(values: Record<string, unknown>): TaskBatchUpdate {
  const updates: Record<string, unknown> = {}
  for (const [field, value] of Object.entries(values)) {
    if (value === undefined || value === '') continue
    if ((CONFIG_FIELDS as readonly string[]).includes(field)) {
      try {
        if (value === 'null') updates[field] = null
        else if (typeof value === 'string') updates[field] = JSON.parse(value)
        else updates[field] = value
      } catch {
        throw new Error(`${field} 必须是有效 JSON，清除覆盖请填写 null`)
      }
    } else {
      updates[field] = value
    }
  }
  return updates as TaskBatchUpdate
}

function ChangeTable({ changes }: { readonly changes: BatchFieldChange[] }) {
  return (
    <Table<BatchFieldChange>
      rowKey="field"
      size="small"
      pagination={false}
      dataSource={changes}
      columns={[
        { title: '字段', dataIndex: 'label', width: 130 },
        {
          title: '修改前', dataIndex: 'old', width: 210,
          render: (_: unknown, row) => <span style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{displayValue(row.old)}</span>,
        },
        {
          title: '修改后', dataIndex: 'new', width: 210,
          render: (_: unknown, row) => <span style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}>{displayValue(row.new)}</span>,
        },
        {
          title: '风险', dataIndex: 'dangerous', width: 70,
          render: (dangerous: boolean) => dangerous ? <Tag color="warning">需确认</Tag> : <Tag>普通</Tag>,
        },
      ]}
    />
  )
}

export default function TaskBatchEditModal({ taskIds, onApplied, onCancel }: Props) {
  const [form] = Form.useForm()
  const [preview, setPreview] = useState<BatchEditPreview | null>(null)
  const [updates, setUpdates] = useState<TaskBatchUpdate>({})
  const [loading, setLoading] = useState(false)

  const changedTasks = useMemo(() => preview?.tasks.filter((task) => task.changes.length > 0) ?? [], [preview])
  const canApply = Boolean(preview?.errors.length === 0 && changedTasks.length > 0)

  const showPreview = async () => {
    let nextUpdates: TaskBatchUpdate
    try {
      nextUpdates = parseUpdates(form.getFieldsValue())
    } catch (error) {
      message.error(error instanceof Error ? error.message : '配置格式错误')
      return
    }
    if (Object.keys(nextUpdates).length === 0) {
      message.warning('请至少修改一个字段')
      return
    }
    setLoading(true)
    try {
      const result = await taskApi.batchPreview(taskIds, nextUpdates)
      setUpdates(nextUpdates)
      setPreview(result)
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: BatchEditPreview } } }).response?.data?.detail
      if (detail) setPreview(detail)
      message.error('预览失败，请检查配置')
    } finally {
      setLoading(false)
    }
  }

  const apply = async () => {
    if (!preview || !canApply) return
    setLoading(true)
    try {
      const result = await taskApi.batchEdit(taskIds, updates, preview.dangerous)
      message.success(`已更新 ${result.updated_count ?? changedTasks.length} 个任务`)
      if (result.runtime_warnings?.length) {
        message.warning(`${result.runtime_warnings.length} 个任务的运行时热更新失败，重启调度器后生效`)
      }
      onApplied()
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: BatchEditPreview } } }).response?.data?.detail
      if (detail) setPreview(detail)
      message.error(detail?.message || '应用失败，未写入任何任务')
    } finally {
      setLoading(false)
    }
  }

  return (
    <Modal
      title={preview ? `批量编辑预览（${changedTasks.length} 个任务有变化）` : `批量编辑 ${taskIds.length} 个任务`}
      open
      width={920}
      onCancel={loading ? undefined : onCancel}
      footer={null}
      destroyOnHidden
    >
      {preview ? (
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          {preview.dangerous && <Alert type="warning" showIcon message="本次修改包含危险字段" description={`需确认：${preview.dangerous_fields.join('、')}。请逐任务核对下面的修改前后差异。`} />}
          {preview.errors.length > 0 && <Alert type="error" showIcon message="以下任务未通过校验，整批不会写入" description={preview.errors.map((item) => `${item.id}: ${item.message}`).join('；')} />}
          {changedTasks.length === 0 && preview.errors.length === 0 && <Empty description="所选任务的字段值没有变化" />}
          <Collapse items={changedTasks.map((task) => ({
            key: task.id,
            label: `${task.name || task.keyword}（${task.id}）· ${task.changes.length} 项变化`,
            children: <ChangeTable changes={task.changes} />,
          }))} />
          <Typography.Text type="secondary">只有全部任务通过校验后才会在同一个事务中写入；未修改字段保持原值。</Typography.Text>
        </Space>
      ) : (
        <Form form={form} layout="vertical" onValuesChange={() => setPreview(null)}>
          <Tabs items={[
            {
              key: 'basic', label: '搜索与价格',
              children: (
                <>
                  <Form.Item label="任务名称" name="name"><Input placeholder="留空则不修改" /></Form.Item>
                  <Form.Item label="关键词" name="keyword"><Input placeholder="留空则不修改" /></Form.Item>
                  <Form.Item label="任务模式" name="mode">
                    <Select allowClear placeholder="留空则不修改" options={[
                      { value: TASK_MODE.NOTIFY, label: TASK_MODE_LABELS[TASK_MODE.NOTIFY] },
                      { value: TASK_MODE.CONFIRM, label: TASK_MODE_LABELS[TASK_MODE.CONFIRM] },
                      { value: TASK_MODE.SEMI_AUTO, label: TASK_MODE_LABELS[TASK_MODE.SEMI_AUTO] },
                      { value: TASK_MODE.AUTO, label: TASK_MODE_LABELS[TASK_MODE.AUTO] },
                    ]} />
                  </Form.Item>
                  <Space size="large" wrap>
                    <Form.Item label="最低价" name="min_price"><InputNumber min={0} placeholder="不修改" /></Form.Item>
                    <Form.Item label="最高价" name="max_price"><InputNumber min={0} placeholder="不修改" /></Form.Item>
                    <Form.Item label="最近发布天数" name="max_publish_days"><InputNumber min={1} max={30} placeholder="不修改" /></Form.Item>
                  </Space>
                  <Form.Item label="排除词" name="exclude_words"><Select mode="tags" placeholder="输入后回车添加" /></Form.Item>
                  <Form.Item label="搜索筛选" name="search_filters"><Select mode="multiple" options={SEARCH_FILTER_OPTIONS} placeholder="留空则不修改" allowClear /></Form.Item>
                  <Form.Item label="评估阈值" name="eval_threshold"><InputNumber min={0} max={100} placeholder="不修改" /></Form.Item>
                </>
              ),
            },
            {
              key: 'schedule', label: '调度与执行',
              children: (
                <>
                  <Space size="large" wrap>
                    <Form.Item label="Cron 表达式" name="cron"><Input placeholder="*/5 * * * *" /></Form.Item>
                    <Form.Item label="使用 Cron" name="use_cron" valuePropName="checked"><Switch /></Form.Item>
                    <Form.Item label="执行间隔（秒）" name="interval_seconds"><InputNumber min={30} max={3600} /></Form.Item>
                    <Form.Item label="抖动（秒）" name="jitter_seconds"><InputNumber min={0} max={300} /></Form.Item>
                    <Form.Item label="免打扰开始" name="quiet_hours_start"><Input placeholder="22:00" /></Form.Item>
                    <Form.Item label="免打扰结束" name="quiet_hours_end"><Input placeholder="08:00" /></Form.Item>
                  </Space>
                  <Space size="large" wrap>
                    <Form.Item label="演练模式" name="dry_run" valuePropName="checked"><Switch /></Form.Item>
                    <Form.Item label="仅捡漏通知" name="notify_bargain_only" valuePropName="checked"><Switch /></Form.Item>
                    <Form.Item label="仅捡漏下单" name="auto_buy_bargain_only" valuePropName="checked"><Switch /></Form.Item>
                  </Space>
                  <Alert type="warning" showIcon message="模式、演练、捡漏触发和评估规则属于危险字段，应用前会展示逐任务差异并要求确认。" />
                </>
              ),
            },
            {
              key: 'advanced', label: '评估与覆盖配置',
              children: (
                <>
                  <Form.Item label="AI 评估提示词" name="ai_prompt"><Input.TextArea rows={3} placeholder="留空则不修改" /></Form.Item>
                  {CONFIG_FIELDS.map((field) => (
                    <Form.Item key={field} label={`${field}（JSON）`} name={field} extra="留空不修改；填写 null 清除覆盖">
                      <Input.TextArea rows={2} placeholder='{"auto_collect_official": true}' />
                    </Form.Item>
                  ))}
                </>
              ),
            },
          ]} />
        </Form>
      )}
      <Space style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 20 }}>
        <Button onClick={onCancel} disabled={loading}>取消</Button>
        {preview && <Button icon={<ArrowLeftOutlined />} onClick={() => setPreview(null)} disabled={loading}>返回修改</Button>}
        {!preview && <Button type="primary" icon={<EyeOutlined />} onClick={() => void showPreview()} loading={loading}>预览变化</Button>}
        {preview && <Button type="primary" danger={preview.dangerous} icon={<CheckOutlined />} onClick={() => void apply()} loading={loading} disabled={!canApply}>确认应用</Button>}
      </Space>
    </Modal>
  )
}
