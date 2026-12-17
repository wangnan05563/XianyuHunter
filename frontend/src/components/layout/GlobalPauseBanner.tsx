import { Alert, Button } from 'antd'
import { openSheetWithNotification } from '../SheetWorkspace/sheetNotifications'
import { useGlobalPause } from '../../contexts/GlobalPauseContext'

/**
 * 跨页全局暂停提示条（FR-05：状态广播到所有页面）
 *
 * 为什么常驻在 Content 顶部而不是只在账号页显示：
 * 用户可能停在任务页/总览页，如果采集已暂停而页面没有任何提示，
 * 会误以为“任务卡住/程序坏了”。提示条同时给出原因和恢复入口。
 */
function formatPauseItem(item: { label: string; reason?: string | null }): string {
  if (item.reason) return `${item.label}（${item.reason}）`
  return item.label
}

export default function GlobalPauseBanner() {
  const { status } = useGlobalPause()
  if (!status?.any_paused) return null

  const paused = status.scopes.filter((item) => item.paused)
  const details = paused
    .map(formatPauseItem)
    .join('；')

  return (
    <Alert
      banner
      type="warning"
      showIcon
      message={status.summary}
      description={`${details}。已提交到平台的订单不会被取消或改写；恢复全局运行需要在账号与风控页二次确认。`}
      action={
        <Button size="small" onClick={() => openSheetWithNotification('/anticrawl')}>
          去账号页恢复
        </Button>
      }
      style={{ borderRadius: 0, flexShrink: 0 }}
    />
  )
}
