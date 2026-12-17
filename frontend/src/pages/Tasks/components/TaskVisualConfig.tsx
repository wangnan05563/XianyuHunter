import { useState } from 'react'
import { Alert, Button, Input, message, Space, Switch, Tag, Typography, Upload } from 'antd'
import type { UploadProps } from 'antd'
import { UploadOutlined } from '@ant-design/icons'
import type { TaskVisualOverride } from '../../../api/types'

export const MAX_VISUAL_REF_IMAGES = 10
export const VISUAL_NOTE = '视觉辅助，非真伪鉴定'
export const MAX_VISUAL_IMAGE_BYTES = 8 * 1024 * 1024

/** 合并新参考图并截断到 10 张；重复项不计入截断。 */
export function appendVisualRefs(
  existing: string[] | undefined,
  incoming: string[],
): { refs: string[]; truncated: boolean } {
  const refs: string[] = []
  let truncated = false
  for (const raw of [...(existing ?? []), ...incoming]) {
    const ref = raw.trim()
    if (!ref || refs.includes(ref)) continue
    if (refs.length >= MAX_VISUAL_REF_IMAGES) {
      truncated = true
      continue
    }
    refs.push(ref)
  }
  return { refs, truncated }
}

function shortRef(ref: string, index: number): string {
  if (ref.startsWith('data:')) return `图片 ${index + 1}（已上传）`
  if (ref.length <= 48) return `图片 ${index + 1}：${ref}`
  return `图片 ${index + 1}：${ref.slice(0, 45)}…`
}

/**
 * 任务编辑器「视觉辅助筛选」区块（FR-34）。
 * 仅写 task.eval_config.visual，不改变后端契约；参考图最多 10 张。
 */
export default function TaskVisualConfig({
  value,
  onChange,
}: {
  readonly value?: TaskVisualOverride | null
  readonly onChange: (next: TaskVisualOverride | null) => void
}) {
  const [draftUrl, setDraftUrl] = useState('')
  const enabled = Boolean(value?.enabled)
  const refs = value?.ref_images ?? []

  const emit = (patch: Partial<TaskVisualOverride>) => {
    const next = { ...value, ...patch }
    const nextRefs = next.ref_images ?? []
    if (!next.enabled && nextRefs.length === 0) {
      onChange(null)
      return
    }
    onChange({ ...next, ref_images: nextRefs })
  }

  const commitRefs = (incoming: string[]) => {
    const merged = appendVisualRefs(refs, incoming)
    if (merged.truncated) {
      message.warning(`参考图最多 ${MAX_VISUAL_REF_IMAGES} 张，超出部分已截断`)
    }
    emit({ ref_images: merged.refs })
  }

  const addUrl = () => {
    const trimmed = draftUrl.trim()
    if (!trimmed) {
      message.warning('请先粘贴参考图 URL')
      return
    }
    commitRefs([trimmed])
    setDraftUrl('')
  }

  const beforeUpload: UploadProps['beforeUpload'] = (file) => {
    if (!file.type.startsWith('image/')) {
      message.warning('仅支持图片文件')
      return Upload.LIST_IGNORE
    }
    if (file.size > MAX_VISUAL_IMAGE_BYTES) {
      message.warning('单张参考图不能超过 8MB')
      return Upload.LIST_IGNORE
    }
    const reader = new FileReader()
    reader.onload = () => {
      if (typeof reader.result === 'string') commitRefs([reader.result])
    }
    reader.onerror = () => message.error('读取参考图失败')
    reader.readAsDataURL(file)
    return false
  }

  const uploadProps: UploadProps = {
    accept: 'image/*',
    multiple: false,
    showUploadList: false,
    beforeUpload,
  }

  return (
    <div data-testid="task-visual-config">
      <Space direction="vertical" size={12} style={{ width: '100%' }}>
        <Space wrap>
          <Switch
            checked={enabled}
            onChange={(checked) => emit({ enabled: checked })}
            aria-label="视觉辅助筛选开关"
          />
          <Typography.Text>
            {enabled ? '已开启视觉辅助筛选' : '未开启视觉辅助筛选'}
          </Typography.Text>
          <Tag color={refs.length > 0 ? 'blue' : 'default'}>
            {refs.length}/{MAX_VISUAL_REF_IMAGES} 张参考图
          </Tag>
        </Space>

        <Alert
          type="info"
          showIcon
          message={VISUAL_NOTE}
          description="用参考图与候选商品图做本地相似度打分，仅作为筛选辅助；不改变关键词/价格主链路，也不构成真伪鉴定。模型不可用时自动降级并保留评估结果。"
        />

        <Space.Compact style={{ width: '100%' }}>
          <Input
            aria-label="参考图 URL"
            placeholder="粘贴图片 URL 或 data:image/...;base64,..."
            value={draftUrl}
            onChange={(e) => setDraftUrl(e.target.value)}
            onPressEnter={addUrl}
            disabled={refs.length >= MAX_VISUAL_REF_IMAGES}
          />
          <Button aria-label="添加参考图" onClick={addUrl} disabled={refs.length >= MAX_VISUAL_REF_IMAGES}>
            添加
          </Button>
        </Space.Compact>

        <Space wrap>
          <Upload {...uploadProps}>
            <Button icon={<UploadOutlined />} disabled={refs.length >= MAX_VISUAL_REF_IMAGES}>
              上传参考图
            </Button>
          </Upload>
          {refs.map((ref, index) => (
            <Tag
              key={`${ref.slice(0, 24)}-${index}`}
              color="blue"
              closable
              onClose={() => emit({ ref_images: refs.filter((_, i) => i !== index) })}
              title={ref.startsWith('data:') ? 'data URL 图片' : ref}
            >
              {shortRef(ref, index)}
            </Tag>
          ))}
          {refs.length === 0 && <Typography.Text type="secondary">尚未添加参考图</Typography.Text>}
        </Space>

        {!enabled && refs.length > 0 && (
          <Typography.Text type="secondary">
            已有 {refs.length} 张参考图，开启开关后才会参与评估。
          </Typography.Text>
        )}
      </Space>
    </div>
  )
}
