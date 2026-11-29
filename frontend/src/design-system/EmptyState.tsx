import type { ReactNode } from 'react'

export type DsEmptyVariant = 'empty' | 'filtered' | 'error' | 'permission'

const DEFAULT_ICONS: Record<DsEmptyVariant, string> = {
  empty: '○',
  filtered: '⌕',
  error: '!',
  permission: '锁',
}

export interface DsEmptyStateProps {
  readonly variant?: DsEmptyVariant
  readonly title: string
  readonly description?: string
  readonly action?: ReactNode
  readonly icon?: ReactNode
  readonly className?: string
}

/**
 * 空态必须区分「没数据 / 筛没了 / 加载失败 / 没权限」。
 * 每类都给出下一步，避免把所有情况都画成一张空桌子。
 */
export default function DsEmptyState({
  variant = 'empty',
  title,
  description,
  action,
  icon,
  className,
}: DsEmptyStateProps) {
  return (
    <div
      className={['ds-empty', `ds-empty--${variant}`, className].filter(Boolean).join(' ')}
      role="status"
      aria-live="polite"
      data-ds-component="empty"
    >
      <span className="ds-empty__icon" aria-hidden="true">
        {icon ?? DEFAULT_ICONS[variant]}
      </span>
      <p className="ds-empty__title">{title}</p>
      {description && <p className="ds-empty__description">{description}</p>}
      {action && <div className="ds-empty__action">{action}</div>}
    </div>
  )
}
