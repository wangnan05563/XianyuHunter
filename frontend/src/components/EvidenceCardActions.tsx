import { useState } from 'react'
import { Button, Space, Typography, message } from 'antd'
import { CopyOutlined, DownloadOutlined } from '@ant-design/icons'
import { itemApi, type EvidenceCardResult } from '../api/item'

/**
 * FR-09 证据卡动作区：一键复制 Markdown / 导出 .md 文件，并展示可追溯来源链接。
 * 卡片内容由后端 evidence-card 端点白名单组装（不含账号/Cookie/地址）。
 */
export default function EvidenceCardActions({
  itemId,
  taskId,
  days,
}: {
  readonly itemId: string
  readonly taskId?: string
  readonly days: number
}) {
  const [card, setCard] = useState<EvidenceCardResult | null>(null)
  const [busy, setBusy] = useState(false)

  const ensureCard = async (): Promise<EvidenceCardResult | null> => {
    if (card) return card
    setBusy(true)
    try {
      const result = await itemApi.getEvidenceCard(itemId, taskId, days)
      setCard(result)
      return result
    } catch {
      message.error('证据卡生成失败，请稍后重试')
      return null
    } finally {
      setBusy(false)
    }
  }

  const handleCopy = async () => {
    const result = await ensureCard()
    if (!result) return
    try {
      await navigator.clipboard.writeText(result.markdown)
      message.success('价格证据卡已复制（Markdown）')
    } catch {
      message.error('复制失败，浏览器未授权剪贴板，请改用导出')
    }
  }

  const handleExport = async () => {
    const result = await ensureCard()
    if (!result) return
    const blob = new Blob([result.markdown], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `xh-evidence-card-${itemId}-${days}d.md`
    anchor.click()
    URL.revokeObjectURL(url)
    message.success('证据卡已导出为 Markdown 文件')
  }

  return (
    <div data-testid="evidence-card-actions" style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
      <Space wrap size={8}>
        <Button size="small" icon={<CopyOutlined />} loading={busy} onClick={handleCopy}>
          复制证据卡
        </Button>
        <Button size="small" icon={<DownloadOutlined />} loading={busy} onClick={handleExport}>
          导出证据卡
        </Button>
        {card && (
          <Typography.Link
            href={card.card.sources.item_url}
            target="_blank"
            rel="noreferrer"
            style={{ fontSize: 12 }}
          >
            商品来源（可追溯）
          </Typography.Link>
        )}
      </Space>
    </div>
  )
}
