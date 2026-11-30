import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import EvidenceCardActions from '../EvidenceCardActions'
import { itemApi } from '../../api/item'

vi.mock('../../api/item', () => ({
  itemApi: { getEvidenceCard: vi.fn() },
}))

const CARD_FIXTURE = {
  card: {
    item_id: 'i1',
    title: 'iPhone 14 128GB 黑色',
    days: 30,
    generated_at: '2026-11-30T12:00:00',
    price_type: 'listing',
    price_type_label: '采集价（在售价）',
    current_price: { price: 3000, ts: '2026-11-29T10:00:00', source: 'detail', source_label: '详情采集' },
    benchmark: { median_price: 3100 },
    historical_low: null,
    psychological_price: null,
    sufficient: true,
    insufficient_reason: null,
    sources: {
      item_url: 'https://www.goofish.com/item?id=i1',
      evidence_link: '/items?focus=i1&days=30',
      data_origin: 'local_snapshot',
    },
  },
  markdown: '# 价格证据卡 · iPhone 14 128GB 黑色\n',
}

describe('EvidenceCardActions（FR-09）', () => {
  let writeText: ReturnType<typeof vi.fn>
  let createObjectURL: ReturnType<typeof vi.fn>
  let revokeObjectURL: ReturnType<typeof vi.fn>

  beforeEach(() => {
    writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    createObjectURL = vi.fn(() => 'blob:x')
    revokeObjectURL = vi.fn()
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: createObjectURL, revokeObjectURL }))
    vi.mocked(itemApi.getEvidenceCard).mockReset().mockResolvedValue(CARD_FIXTURE as never)
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
  })

  it('复制按钮懒加载卡片并写入 Markdown 到剪贴板', async () => {
    render(<EvidenceCardActions itemId="i1" taskId="t1" days={30} />)
    expect(itemApi.getEvidenceCard).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: /复制证据卡/ }))
    await waitFor(() => expect(itemApi.getEvidenceCard).toHaveBeenCalledWith('i1', 't1', 30))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(CARD_FIXTURE.markdown))
    expect(await screen.findByText('商品来源（可追溯）')).toBeTruthy()
  })

  it('导出按钮下载 Markdown 文件且文件名含商品与区间', async () => {
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    render(<EvidenceCardActions itemId="i1" days={7} />)
    fireEvent.click(screen.getByRole('button', { name: /导出证据卡/ }))
    await waitFor(() => expect(createObjectURL).toHaveBeenCalled())
    expect(clickSpy).toHaveBeenCalled()
    const anchor = clickSpy.mock.instances[0] as HTMLAnchorElement
    expect(anchor.download).toBe('xh-evidence-card-i1-7d.md')
    expect(revokeObjectURL).toHaveBeenCalled()
    clickSpy.mockRestore()
  })

  it('剪贴板被拒绝时提示改用导出，不抛未捕获异常', async () => {
    writeText.mockRejectedValue(new Error('denied'))
    render(<EvidenceCardActions itemId="i1" days={30} />)
    fireEvent.click(screen.getByRole('button', { name: /复制证据卡/ }))
    expect(await screen.findByText(/复制失败，浏览器未授权剪贴板，请改用导出/)).toBeTruthy()
  })

  it('接口失败时提示生成失败', async () => {
    vi.mocked(itemApi.getEvidenceCard).mockRejectedValue(new Error('500'))
    render(<EvidenceCardActions itemId="i1" days={30} />)
    fireEvent.click(screen.getByRole('button', { name: /复制证据卡/ }))
    expect(await screen.findByText('证据卡生成失败，请稍后重试')).toBeTruthy()
  })
})
