import type { ReactNode } from 'react'

export type DsStatusTone = 'neutral' | 'success' | 'warning' | 'danger' | 'info'

export interface DsStatusProps {
  readonly tone: DsStatusTone
  readonly children: ReactNode
  readonly className?: string
}

/** 状态标记：颜色 + 文字同时表达，读屏和色弱用户不依赖色相。 */
export default function DsStatus({ tone, children, className }: DsStatusProps) {
  return (
    <span
      className={['ds-status', tone !== 'neutral' ? `ds-status--${tone}` : '', className]
        .filter(Boolean)
        .join(' ')}
      data-ds-component="status"
    >
      <span className="ds-status__dot" aria-hidden="true" />
      {children}
    </span>
  )
}
