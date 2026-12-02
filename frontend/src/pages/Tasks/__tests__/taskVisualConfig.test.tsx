import { describe, expect, it, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import TaskVisualConfig, {
  appendVisualRefs,
  MAX_VISUAL_REF_IMAGES,
  VISUAL_NOTE,
} from '../components/TaskVisualConfig'

describe('任务编辑器视觉辅助筛选（FR-34 / T06884）', () => {
  it('展示「视觉辅助，非真伪鉴定」标注与开关', () => {
    render(<TaskVisualConfig value={null} onChange={() => {}} />)
    expect(screen.getByText(VISUAL_NOTE)).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: '视觉辅助筛选开关' })).not.toBeChecked()
    expect(screen.getByText(`0/${MAX_VISUAL_REF_IMAGES} 张参考图`)).toBeInTheDocument()
  })

  it('切换开关写入 eval_config.visual.enabled，且保留 ref_images', () => {
    const onChange = vi.fn()
    render(
      <TaskVisualConfig
        value={{ enabled: false, ref_images: ['https://img.example/a.png'] }}
        onChange={onChange}
      />,
    )
    fireEvent.click(screen.getByRole('switch', { name: '视觉辅助筛选开关' }))
    expect(onChange).toHaveBeenCalledWith({
      enabled: true,
      ref_images: ['https://img.example/a.png'],
    })
  })

  it('添加 URL 后回写 ref_images', () => {
    const onChange = vi.fn()
    render(<TaskVisualConfig value={{ enabled: true, ref_images: [] }} onChange={onChange} />)
    fireEvent.change(screen.getByLabelText('参考图 URL'), {
      target: { value: 'https://img.example/a.png' },
    })
    fireEvent.click(screen.getByRole('button', { name: '添加参考图' }))
    expect(onChange).toHaveBeenCalledWith({
      enabled: true,
      ref_images: ['https://img.example/a.png'],
    })
  })

  it('超过 10 张时截断，且重复 URL 不计入截断', () => {
    const existing = Array.from({ length: MAX_VISUAL_REF_IMAGES }, (_, i) => `https://img.example/${i}.png`)
    const overflow = appendVisualRefs(existing, ['https://img.example/10.png'])
    expect(overflow.refs).toHaveLength(MAX_VISUAL_REF_IMAGES)
    expect(overflow.truncated).toBe(true)

    const duplicated = appendVisualRefs(['https://img.example/a.png'], ['https://img.example/a.png'])
    expect(duplicated.refs).toEqual(['https://img.example/a.png'])
    expect(duplicated.truncated).toBe(false)
  })
})
