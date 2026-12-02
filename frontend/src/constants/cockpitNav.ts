/** 四期一级信息架构：固定 7 个入口。
 * 旧菜单不删除，由 useMenuConfig 统一收进「高级设置 / 维护」。
 * path 同时作为 AntD Menu 的 key，避免再维护一张 path→key 映射。
 * 文案统一走 locales 层（T06904 / NFR-14），不在本文件硬编码。
 */
import { t } from '../locales'

export interface CockpitNavItem {
  readonly path: string
  readonly label: string
  readonly icon: string
  readonly description: string
}

export const COCKPIT_ADVANCED_KEY = 'sub-advanced'
export const COCKPIT_ADVANCED_LABEL = t('nav.advanced')

export const COCKPIT_NAV: readonly CockpitNavItem[] = [
  { path: '/', label: t('nav.overview.label'), icon: 'DashboardOutlined', description: t('nav.overview.description') },
  { path: '/opportunities', label: t('nav.opportunities.label'), icon: 'AimOutlined', description: t('nav.opportunities.description') },
  { path: '/tasks', label: t('nav.tasks.label'), icon: 'UnorderedListOutlined', description: t('nav.tasks.description') },
  { path: '/price', label: t('nav.price.label'), icon: 'DollarOutlined', description: t('nav.price.description') },
  { path: '/accounts', label: t('nav.accounts.label'), icon: 'SafetyCertificateOutlined', description: t('nav.accounts.description') },
  { path: '/inbox', label: t('nav.inbox.label'), icon: 'NotificationOutlined', description: t('nav.inbox.description') },
  { path: '/copilot', label: t('nav.copilot.label'), icon: 'RobotOutlined', description: t('nav.copilot.description') },
]

/** 返回一级入口的精确匹配；/price/xxx 这类详情页回退到 /price。 */
export function findCockpitNav(pathname: string): CockpitNavItem | undefined {
  return [...COCKPIT_NAV]
    .sort((a, b) => b.path.length - a.path.length)
    .find((item) => pathname === item.path || (item.path !== '/' && pathname.startsWith(`${item.path}/`)))
}
