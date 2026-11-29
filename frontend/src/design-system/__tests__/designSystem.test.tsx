import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { Form, Input, theme } from 'antd'
import {
  DsButton,
  DsCard,
  DsChart,
  DsEmptyState,
  DsField,
  DsStatus,
  DsTable,
  brand,
  createAntdTheme,
  fontSize,
  radius,
} from '../index'

describe('四期设计系统：品牌令牌与组件基座（T06771）', () => {
  it('品牌令牌与 docs/assets/brand/xianyu-hunter-brand.json 对齐', () => {
    const brandDoc = JSON.parse(
      readFileSync(resolve(process.cwd(), '../docs/assets/brand/xianyu-hunter-brand.json'), 'utf-8'),
    ) as {
      raw: Record<string, string>
      semantic: Record<string, string>
    }

    expect(brand.primary).toBe(brandDoc.raw.orange600)
    expect(brand.hover).toBe(brandDoc.raw.orange500)
    expect(brand.ink).toBe(brandDoc.raw.orange800)
    expect(brand.soft).toBe(brandDoc.raw.orange50)
    expect(fontSize.lg).toBe(brandDoc.semantic['fs-lg'])
    expect(radius.sm).toBe(brandDoc.semantic['r-sm'])
    expect(radius.md).toBe(brandDoc.semantic['r-md'])
    expect(radius.lg).toBe(brandDoc.semantic['r-lg'])
  })

  it('暗色令牌覆盖背景、表面、文本、边框与品牌软底', () => {
    const css = readFileSync(resolve(process.cwd(), 'src/design-system/tokens.css'), 'utf-8')
    const darkBlock = css.slice(css.indexOf('[data-theme="dark"]'))
    for (const token of ['bg', 'surface', 'surface-alt', 'text', 'text-2', 'text-muted', 'line', 'brand-soft']) {
      expect(darkBlock).toContain(`--ds-${token}:`)
    }
  })

  it('主题令牌使用品牌橙，暗色切换 darkAlgorithm 且不丢品牌主色', () => {
    const light = createAntdTheme(false)
    const dark = createAntdTheme(true)
    expect(light.token?.colorPrimary).toBe(brand.primary)
    expect(dark.token?.colorPrimary).toBe(brand.primary)
    expect(light.algorithm).toBe(theme.defaultAlgorithm)
    expect(dark.algorithm).toBe(theme.darkAlgorithm)
    expect(dark.token?.colorBgContainer).not.toBe(light.token?.colorBgContainer)
  })

  it('按钮、卡片、字段、表格都通过统一基座渲染', () => {
    const onClick = vi.fn()
    const { container } = render(
      <>
        <DsButton type="primary" onClick={onClick}>
          新建任务
        </DsButton>
        <DsCard title="今日简报" subtitle="本机采集">
          <span>6 个机会</span>
        </DsCard>
        <Form>
          <DsField label="关键词" name="keyword">
            <Input />
          </DsField>
        </Form>
        <DsTable
          rowKey="id"
          pagination={false}
          columns={[{ title: '商品', dataIndex: 'title' }]}
          dataSource={[{ id: 1, title: 'MacBook Air M2' }]}
        />
      </>,
    )

    expect(screen.getByRole('button', { name: '新建任务' })).toHaveClass('ds-button')
    expect(screen.getByRole('heading', { name: '今日简报' })).toBeInTheDocument()
    expect(screen.getByText('本机采集')).toBeInTheDocument()
    expect(screen.getByLabelText('关键词')).toBeInTheDocument()
    expect(screen.getByText('MacBook Air M2')).toBeInTheDocument()
    expect(container.querySelectorAll('.ds-card')).toHaveLength(1)
  })

  it('走势图只用真实样本，样本不足时明确降级', () => {
    const { container, rerender } = render(
      <DsChart values={[4200, 3999, 3890]} ariaLabel="近 3 次采集价，最低 3890 元" />,
    )
    expect(screen.getByRole('img', { name: '近 3 次采集价，最低 3890 元' })).toBeInTheDocument()
    expect(container.querySelectorAll('.ds-chart__line')).toHaveLength(1)
    expect(container.querySelectorAll('.ds-chart__point')).toHaveLength(3)

    rerender(<DsChart values={[3999]} ariaLabel="近 1 次采集价" />)
    expect(screen.getByRole('img', { name: '近 1 次采集价' })).toHaveTextContent('样本不足')
    expect(container.querySelectorAll('.ds-chart__line')).toHaveLength(0)
  })

  it('空态区分筛选无结果并给出下一步，状态徽标同时给文字', () => {
    render(
      <>
        <DsEmptyState
          variant="filtered"
          title="筛选没有结果"
          description="当前价格带内没有机会"
          action={<DsButton>清空筛选</DsButton>}
        />
        <DsStatus tone="warning">账号需关注</DsStatus>
      </>,
    )
    expect(screen.getByRole('status')).toHaveClass('ds-empty--filtered')
    expect(screen.getByText('筛选没有结果')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '清空筛选' })).toBeInTheDocument()
    expect(screen.getByText('账号需关注')).toHaveClass('ds-status')
    expect(screen.getByText('账号需关注').querySelector('.ds-status__dot')).not.toBeNull()
  })
})
