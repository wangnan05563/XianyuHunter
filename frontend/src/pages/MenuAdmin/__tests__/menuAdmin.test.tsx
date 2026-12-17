// frontend/src/pages/MenuAdmin/__tests__/menuAdmin.test.tsx
// 菜单管理页回归：未保存状态、保存载荷、加载失败重试。
// 这里锁住本轮真实修复的根因：可见性切换必须按“新值 vs 服务端值”计算 dirty。
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router-dom'
import { App as AntdApp } from 'antd'

const { menuApiMock } = vi.hoisted(() => ({
  menuApiMock: {
    get: vi.fn(),
    getAll: vi.fn(),
    update: vi.fn(),
    reset: vi.fn(),
  },
}))

vi.mock('../../../api', () => ({ menuApi: menuApiMock }))

import MenuAdmin from '../index'
import { requestNavigation } from '../../../utils/navigationGuard'

type FixtureMenu = {
  key: string
  label: string
  icon: string
  path: string
  sort_order: number
  visible: boolean
  locked?: boolean
  category: string
}

const BASE_MENUS: FixtureMenu[] = [
  { key: 'dashboard', label: '仪表盘', icon: 'DashboardOutlined', path: '/', sort_order: 1, visible: true, category: 'overview' },
  { key: 'tasks', label: '任务管理', icon: 'UnorderedListOutlined', path: '/tasks', sort_order: 10, visible: true, category: 'data_view' },
  { key: 'menu_admin', label: '菜单管理', icon: 'SettingOutlined', path: '/menu-admin', sort_order: 999, visible: true, locked: true, category: 'other' },
]

let serverMenus: FixtureMenu[] = []

function resetServerMenus() {
  serverMenus = BASE_MENUS.map((m) => ({ ...m }))
}

function renderPage() {
  const router = createMemoryRouter(
    [
      { path: '/menu-admin', element: <MenuAdmin /> },
      { path: '/other', element: <div>其他页面</div> },
    ],
    { initialEntries: ['/menu-admin'] },
  )
  render(
    <AntdApp>
      <RouterProvider router={router} />
    </AntdApp>,
  )
  return router
}

beforeEach(() => {
  Object.values(menuApiMock).forEach((m) => m.mockReset())
  resetServerMenus()
  menuApiMock.getAll.mockImplementation(async () => serverMenus.map((m) => ({ ...m })))
  menuApiMock.update.mockImplementation(async (items: Array<{ key: string; visible?: boolean; sort_order?: number }>) => {
    serverMenus = serverMenus.map((m) => {
      const patch = items.find((item) => item.key === m.key)
      return patch ? { ...m, ...patch } : m
    })
    return { ok: true }
  })
  menuApiMock.reset.mockResolvedValue({ ok: true })
})

describe('菜单管理页回归', () => {
  it('可见性切换立即进入未保存态，并只提交被修改项', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByRole('heading', { name: '菜单管理' })).toBeInTheDocument())

    const switchEl = await screen.findByRole('switch', { name: '任务管理 是否可见' })
    expect(switchEl).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(switchEl)

    await waitFor(() => expect(switchEl).toHaveAttribute('aria-checked', 'false'))
    const row = screen.getByText('任务管理').closest('tr')
    expect(row).not.toBeNull()
    expect(within(row as HTMLElement).getByText('未保存')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /保存/ })).toBeEnabled()

    fireEvent.click(screen.getByRole('button', { name: /保存/ }))
    await waitFor(() => expect(menuApiMock.update).toHaveBeenCalledWith([{ key: 'tasks', visible: false, sort_order: 10 }]))
    await waitFor(() => expect(screen.getByText('已保存 1 项修改')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: /保存/ })).toBeDisabled()
  })

  it('排序值修改同样产生 dirty，保存载荷包含新排序', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByRole('heading', { name: '菜单管理' })).toBeInTheDocument())

    const input = await screen.findByRole('spinbutton', { name: '任务管理 排序值' })
    fireEvent.change(input, { target: { value: '5' } })
    fireEvent.blur(input)

    const row = screen.getByText('任务管理').closest('tr')
    expect(within(row as HTMLElement).getByText('未保存')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /保存/ }))
    await waitFor(() => expect(menuApiMock.update).toHaveBeenCalledWith([{ key: 'tasks', visible: true, sort_order: 5 }]))
  })

  it('可见菜单排序值重复时阻止保存，改为唯一值后恢复', async () => {
    renderPage()
    await waitFor(() => expect(screen.getByRole('heading', { name: '菜单管理' })).toBeInTheDocument())

    const input = await screen.findByRole('spinbutton', { name: '任务管理 排序值' })
    fireEvent.change(input, { target: { value: '999' } })
    fireEvent.blur(input)

    await waitFor(() => expect(screen.getByText('可见菜单的排序值重复')).toBeInTheDocument())
    expect(screen.getByText(/排序值 999 被多个可见菜单使用/)).toBeInTheDocument()
    expect(input).toHaveAttribute('aria-describedby', 'menu-sort-duplicate-hint')
    expect(screen.getByRole('button', { name: /保存/ })).toBeDisabled()
    expect(menuApiMock.update).not.toHaveBeenCalled()

    fireEvent.change(input, { target: { value: '500' } })
    fireEvent.blur(input)
    await waitFor(() => expect(screen.queryByText('可见菜单的排序值重复')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: /保存/ })).toBeEnabled()

    fireEvent.click(screen.getByRole('button', { name: /保存/ }))
    await waitFor(() => expect(menuApiMock.update).toHaveBeenCalledWith([{ key: 'tasks', visible: true, sort_order: 500 }]))
  })

  it('加载失败展示持久错误态，点击重新加载后恢复表格', async () => {
    menuApiMock.getAll.mockRejectedValueOnce(new Error('mock load failed'))
    renderPage()

    await waitFor(() => expect(screen.getByText('菜单配置加载失败')).toBeInTheDocument())
    expect(screen.getByRole('button', { name: '重新加载' })).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重新加载' }))
    await waitFor(() => expect(screen.getByText('任务管理')).toBeInTheDocument())
    expect(screen.queryByText('菜单配置加载失败')).not.toBeInTheDocument()
  })

  it('有未保存修改时拦截 SPA 内部跳转，取消保留当前页，确认后离开', async () => {
    const router = renderPage()
    await waitFor(() => expect(screen.getByRole('heading', { name: '菜单管理' })).toBeInTheDocument())

    fireEvent.click(await screen.findByRole('switch', { name: '任务管理 是否可见' }))
    await waitFor(() => expect(screen.getByRole('button', { name: /保存/ })).toBeEnabled())

    let navPromise: Promise<void> = Promise.resolve()
    await act(async () => {
      navPromise = requestNavigation('/other', '/menu-admin', () => {
        void router.navigate('/other').catch(() => {})
      })
      // 只等守卫把确认框打开，不等用户点击；否则会卡在 act 里
      await Promise.resolve()
    })
    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())
    expect(within(screen.getByRole('dialog')).getAllByText('放弃未保存的修改？').length).toBeGreaterThan(0)
    expect(screen.getByText(/当前有 1 项菜单配置修改尚未保存/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '继续编辑' }))
    await act(async () => {
      await navPromise
    })
    await waitFor(() => {
      const dialog = screen.queryByRole('dialog')
      // jsdom 不会派发 rc-motion 的 transitionend，关闭中的弹窗可能留在 DOM；
      // 只要进入 leave 或已移除，就说明 onCancel -> setOpen(false) 已生效。
      expect(dialog === null || dialog.classList.contains('ant-zoom-leave')).toBe(true)
    })
    expect(router.state.location.pathname).toBe('/menu-admin')
    expect(screen.getByRole('button', { name: /保存/ })).toBeEnabled()

    await act(async () => {
      navPromise = requestNavigation('/other', '/menu-admin', () => {
        void router.navigate('/other').catch(() => {})
      })
      await Promise.resolve()
    })
    await waitFor(() => expect(screen.getByRole('dialog')).not.toHaveClass('ant-zoom-leave'))
    fireEvent.click(screen.getByRole('button', { name: '放弃修改' }))
    await act(async () => {
      await navPromise
    })
    // T08696：全量并发时本机 jsdom 主线程常被阻塞数秒，默认 5s 的 waitFor 会先超时；
    // 放宽到 15s，只影响等待上限，不改变断言内容。
    await waitFor(() => expect(router.state.location.pathname).toBe('/other'), { timeout: 15000 })
  })
})
