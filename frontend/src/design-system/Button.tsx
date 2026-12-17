import type { ReactNode } from 'react'
import { Button, type ButtonProps } from 'antd'

export type DsButtonProps = Readonly<ButtonProps> & {
  readonly children?: ReactNode
}

/**
 * 四期按钮基座：保留 Ant Design 的键盘与加载态能力，只统一品牌圆角、
 * 字重和 focus ring。业务按钮必须从这里进入，避免页面各自写颜色。
 */
export default function DsButton({ className, children, ...rest }: DsButtonProps) {
  return (
    <Button
      {...rest}
      className={['ds-button', className].filter(Boolean).join(' ')}
      data-ds-component="button"
    >
      {children}
    </Button>
  )
}
