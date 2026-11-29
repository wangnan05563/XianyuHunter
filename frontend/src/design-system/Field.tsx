import type { ReactNode } from 'react'
import { Form, type FormItemProps } from 'antd'

export interface DsFieldProps extends FormItemProps {
  readonly children?: ReactNode
}

/** 四期表单字段：统一标签色、间距与必填提示，不改变 Form 校验语义。 */
export default function DsField({ className, children, ...rest }: DsFieldProps) {
  return (
    <Form.Item
      {...rest}
      className={['ds-field', className].filter(Boolean).join(' ')}
      data-ds-component="field"
    >
      {children}
    </Form.Item>
  )
}
