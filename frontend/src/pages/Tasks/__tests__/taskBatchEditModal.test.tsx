import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'

const apiMocks = vi.hoisted(() => ({ batchPreview: vi.fn(), batchEdit: vi.fn() }))

vi.mock('../../../api', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>()
  return {
    ...actual,
    taskApi: {
      ...(actual.taskApi as Record<string, unknown>),
      batchPreview: apiMocks.batchPreview,
      batchEdit: apiMocks.batchEdit,
    },
  }
})

import TaskBatchEditModal from '../TaskBatchEditModal'

beforeEach(() => {
  apiMocks.batchPreview.mockReset()
  apiMocks.batchEdit.mockReset()
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    value: () => ({ matches: false, addListener: () => {}, removeListener: () => {} }),
  })
})

const preview = {
  tasks: [{
    id: 't1', name: '相机任务', keyword: '相机', status: 'running',
    changes: [
      { field: 'keyword', label: '关键词', old: '相机', new: '相机 二手', dangerous: false },
      { field: 'dry_run', label: '演练模式', old: true, new: false, dangerous: true },
    ],
  }],
  errors: [],
  dangerous: true,
  dangerous_fields: ['dry_run'],
  changed_count: 1,
}

describe('批量编辑预览与确认', () => {
  it('先请求服务端预览，展示逐任务差异，再带危险确认应用', async () => {
    apiMocks.batchPreview.mockResolvedValue(preview)
    apiMocks.batchEdit.mockResolvedValue({ ...preview, updated_count: 1 })
    const onApplied = vi.fn()
    render(<TaskBatchEditModal taskIds={['t1']} onApplied={onApplied} onCancel={() => {}} />)

    fireEvent.change(screen.getByLabelText('关键词'), { target: { value: '相机 二手' } })
    fireEvent.click(screen.getByRole('button', { name: /预\s*览\s*变\s*化/ }))
    expect(await screen.findByText(/本次修改包含危险字段/)).toBeInTheDocument()
    expect(apiMocks.batchPreview).toHaveBeenCalledWith(['t1'], { keyword: '相机 二手' })
    expect(apiMocks.batchEdit).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: /确\s*认\s*应\s*用/ }))
    await waitFor(() => expect(apiMocks.batchEdit).toHaveBeenCalledWith(['t1'], { keyword: '相机 二手' }, true))
    expect(onApplied).toHaveBeenCalledOnce()
  })

  it('任一任务校验失败时禁止应用整批', async () => {
    apiMocks.batchPreview.mockResolvedValue({
      ...preview,
      tasks: [],
      errors: [{ id: 't1', message: 'min_price 不能大于 max_price' }],
      changed_count: 0,
    })
    render(<TaskBatchEditModal taskIds={['t1']} onApplied={() => {}} onCancel={() => {}} />)
    fireEvent.change(screen.getByLabelText('关键词'), { target: { value: '新关键词' } })
    fireEvent.click(screen.getByRole('button', { name: /预\s*览\s*变\s*化/ }))
    expect(await screen.findByText(/以下任务未通过校验/)).toBeInTheDocument()
    const applyButton = screen.getByRole('button', { name: /确\s*认\s*应\s*用/ })
    expect(applyButton).toBeDisabled()
  })
})
