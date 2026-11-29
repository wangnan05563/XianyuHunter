import { useId, type ReactNode } from 'react'

export interface DsCardProps {
  readonly title?: ReactNode
  readonly subtitle?: ReactNode
  readonly extra?: ReactNode
  readonly children: ReactNode
  readonly className?: string
  readonly bodyClassName?: string
}

/** 四期卡片：以标题 + 说明 + 操作为最小结构，统一卡片间距、圆角与暗色表面。 */
export default function DsCard({
  title,
  subtitle,
  extra,
  children,
  className,
  bodyClassName,
}: DsCardProps) {
  const titleId = useId()

  return (
    <section
      className={['ds-card', className].filter(Boolean).join(' ')}
      aria-labelledby={title ? titleId : undefined}
      data-ds-component="card"
    >
      {(title || subtitle || extra) && (
        <header className="ds-card__header">
          <div>
            {title && (
              <h3 className="ds-card__title" id={titleId}>
                {title}
              </h3>
            )}
            {subtitle && <p className="ds-card__subtitle">{subtitle}</p>}
          </div>
          {extra && <div className="ds-card__extra">{extra}</div>}
        </header>
      )}
      <div className={['ds-card__body', bodyClassName].filter(Boolean).join(' ')}>{children}</div>
    </section>
  )
}
