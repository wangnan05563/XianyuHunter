/** 四期一级信息架构：固定 7 个入口。
 * 旧菜单不删除，由 useMenuConfig 统一收进「高级设置 / 维护」。
 * path 同时作为 AntD Menu 的 key，避免再维护一张 path→key 映射。
 */

export interface CockpitNavItem {
  readonly path: string
  readonly label: string
  readonly icon: string
  readonly description: string
}

export const COCKPIT_ADVANCED_KEY = 'sub-advanced'
export const COCKPIT_ADVANCED_LABEL = '高级设置 / 维护'

export const COCKPIT_NAV: readonly CockpitNavItem[] = [
  { path: '/', label: '总览', icon: 'DashboardOutlined', description: '今天先看什么' },
  { path: '/opportunities', label: '机会中心', icon: 'AimOutlined', description: '逐个决策' },
  { path: '/tasks', label: '任务编排', icon: 'UnorderedListOutlined', description: '管理生产线' },
  { path: '/price', label: '价格情报', icon: 'DollarOutlined', description: '看价格证据' },
  { path: '/accounts', label: '账号与风控', icon: 'SafetyCertificateOutlined', description: '确认还能不能跑' },
  { path: '/inbox', label: '行动中心', icon: 'NotificationOutlined', description: '处理需要你的事' },
  { path: '/copilot', label: 'AI 副驾', icon: 'RobotOutlined', description: '查、解释、提案' },
]

/** 返回一级入口的精确匹配；/price/xxx 这类详情页回退到 /price。 */
export function findCockpitNav(pathname: string): CockpitNavItem | undefined {
  return [...COCKPIT_NAV]
    .sort((a, b) => b.path.length - a.path.length)
    .find((item) => pathname === item.path || (item.path !== '/' && pathname.startsWith(`${item.path}/`)))
}
