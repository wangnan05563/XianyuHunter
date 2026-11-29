import { Table, type TableProps } from 'antd'

export type DsTableProps<RecordType extends object> = TableProps<RecordType> & {
  readonly wrapperClassName?: string
}

/**
 * 四期表格：只统一表头、行 hover、圆角与暗色边框。
 * 排序、分页、虚拟滚动仍由 AntD 承担，避免再造一套表格。
 */
export default function DsTable<RecordType extends object>({
  className,
  wrapperClassName,
  ...rest
}: DsTableProps<RecordType>) {
  return (
    <div className={['ds-table-wrap', wrapperClassName].filter(Boolean).join(' ')}>
      <Table<RecordType>
        {...rest}
        className={['ds-table', className].filter(Boolean).join(' ')}
        data-ds-component="table"
      />
    </div>
  )
}
