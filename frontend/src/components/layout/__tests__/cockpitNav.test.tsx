import { describe, expect, it } from 'vitest'
import type { MenuGroup, MenuItem } from '../../../api/menu'
import { COCKPIT_NAV } from '../../../constants/cockpitNav'
import {
  buildCockpitCommandItems,
  buildCockpitMenuItems,
  findCockpitOpenKeys,
  flattenCockpitMenuKeys,
} from '../../../hooks/useMenuConfig'
import { buildBreadcrumbs } from '../breadcrumb'

function item(path: string, label: string, category = 'data_view', sort = 10): MenuItem {
  return {
    key: path.replaceAll('/', '_') || 'home',
    label,
    path,
    icon: 'ShoppingOutlined',
    sort_order: sort,
    visible: true,
    category,
  }
}

const MENUS: MenuItem[] = [
  item('/', '仪表盘', 'overview', 1),
  item('/tasks', '任务管理', 'data_view', 10),
  item('/items', '商品中心', 'data_view', 11),
  item('/anticrawl', '反爬登录', 'data_view', 12),
  item('/notifications', '通知中心', 'data_view', 13),
  item('/chatbot', '智能客服', 'data_view', 14),
]
const GROUPS: MenuGroup[] = [{ key: 'data_view', label: '数据查看', icon: 'BarChartOutlined' }]

describe('四期一级信息架构（T06772）', () => {
  it('一级只保留 7 个入口，旧菜单全部收进高级设置', () => {
    const menu = buildCockpitMenuItems(MENUS, GROUPS)
    const topLevel = menu.filter((node) => !('type' in node) && node.key !== 'sub-advanced')
    expect(topLevel.map((node) => ('key' in node ? node.key : ''))).toEqual(
      COCKPIT_NAV.map((nav) => nav.path),
    )

    const advanced = menu.find((node) => 'key' in node && node.key === 'sub-advanced')
    expect(advanced && 'children' in advanced).toBe(true)
    const advancedText = JSON.stringify(advanced && 'children' in advanced ? advanced.children : [])
    expect(advancedText).toContain('数据查看')
    expect(advancedText).toContain('商品中心')
    // 一级已有的 /tasks 不再在高级设置里重复出现
    expect(flattenCockpitMenuKeys(menu).filter((key) => key === '/tasks')).toHaveLength(1)
  })

  it('旧路由深链能自动展开高级设置，且不被 404 逻辑拦截', () => {
    const menu = buildCockpitMenuItems(MENUS, GROUPS)
    expect(findCockpitOpenKeys(menu, '/items')).toEqual(['sub-advanced', 'sub-data_view'])
    expect(flattenCockpitMenuKeys(menu)).toContain('/anticrawl')
    expect(flattenCockpitMenuKeys(menu)).toContain('/notifications')
  })

  it('面包屑识别新一级入口，同时保留旧页面标签', () => {
    expect(buildBreadcrumbs('/opportunities', MENUS)).toEqual([
      { label: '首页', href: '/' },
      { label: '机会中心', current: true },
    ])
    expect(buildBreadcrumbs('/price', MENUS)).toEqual([
      { label: '首页', href: '/' },
      { label: '价格情报', current: true },
    ])
    expect(buildBreadcrumbs('/tasks', MENUS)).toEqual([
      { label: '首页', href: '/' },
      { label: '任务编排', current: true },
    ])
    expect(buildBreadcrumbs('/items', MENUS)).toEqual([
      { label: '首页', href: '/' },
      { label: '数据查看' },
      { label: '商品中心', current: true },
    ])
  })

  it('命令面板覆盖一级 7 项与高级设置，且不重复', () => {
    const commands = buildCockpitCommandItems(MENUS)
    expect(commands.slice(0, 7).map((command) => command.key)).toEqual(
      COCKPIT_NAV.map((nav) => nav.path),
    )
    expect(commands.some((command) => command.key === '/items')).toBe(true)
    expect(commands.filter((command) => command.key === '/tasks')).toHaveLength(1)
  })
})
