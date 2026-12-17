import { PauseCircleOutlined, PlayCircleOutlined } from '@ant-design/icons'
import { TipButton } from '@/components/TipButton'
import { openSheetWithNotification } from '../SheetWorkspace/sheetNotifications'
import { describePausedScopes, useGlobalPause } from '../../contexts/GlobalPauseContext'

/**
 * 顶栏全局暂停状态灯（FR-05）
 *
 * 为什么用图标 + 暂停时才显示文字：
 * Header 右侧已有大量快捷按钮，常态下只留一个小圆点/播放图标；
 * 一旦任一通道暂停，补“已暂停”三个字，确保用户不用悬停也能注意到。
 * 点击统一打开账号与风控页，避免在顶栏直接做恢复（恢复需要二次确认）。
 */
export default function GlobalPauseBadge() {
  const { status, loading } = useGlobalPause()
  const pausedCount = status?.paused_scopes?.length ?? 0
  const anyPaused = pausedCount > 0
  const summary = loading ? '全局暂停状态读取中' : describePausedScopes(status)
  const tip = anyPaused
    ? `${summary}。点击打开账号与风控页，恢复需要二次确认`
    : '全局运行正常：采集、评估、执行均未暂停'
  let color = '#52c41a'
  if (loading) {
    color = '#bfbfbf'
  } else if (anyPaused) {
    color = '#faad14'
  }

  return (
    <TipButton
      tip={tip}
      type="text"
      size="small"
      aria-label={`全局暂停状态：${summary}`}
      data-testid="global-pause-badge"
      onClick={() => openSheetWithNotification('/anticrawl')}
      style={{ paddingInline: 6, height: 28 }}
    >
      {anyPaused ? (
        <PauseCircleOutlined style={{ color, fontSize: 16 }} />
      ) : (
        <PlayCircleOutlined style={{ color, fontSize: 16 }} />
      )}
      {anyPaused && (
        <span style={{ marginLeft: 4, color, fontSize: 12, fontWeight: 600 }}>
          已暂停
        </span>
      )}
    </TipButton>
  )
}
