import type { ReactNode } from 'react'
import { menuLabelForPath } from '../../api/menu'
import {
  DashboardOutlined,
  UnorderedListOutlined,
  ShoppingOutlined,
  ThunderboltOutlined,
  AuditOutlined,
  FieldTimeOutlined,
  FileTextOutlined,
  BugOutlined,
  DollarOutlined,
  SafetyCertificateOutlined,
  AimOutlined,
  SearchOutlined,
  BellOutlined,
  HistoryOutlined,
  RobotOutlined,
  MessageOutlined,
  ClearOutlined,
  DatabaseOutlined,
  CloudDownloadOutlined,
  ExperimentOutlined,
  InfoCircleOutlined,
  BlockOutlined,
  SettingOutlined,
  GlobalOutlined,
  NotificationOutlined,
} from '@ant-design/icons'
import { lazyRetry } from '../../utils/lazyRetry'
import { t } from '../../locales'

export interface SheetMeta {
  /** 稳定路径或带 :param 的模式（如 /tasks/:id） */
  path: string
  /** 标签栏标题 */
  title: string
  /** 标签栏图标 */
  icon: ReactNode
  /** 懒加载页面组件（复用 App.tsx 的 lazyRetry） */
  component: React.LazyExoticComponent<React.ComponentType<any>>
}

/**
 * sheet 页映射表：path → 页面组件 + 元数据
 *
 * 为什么独立维护而非从 App.tsx 提取：
 * 1. App.tsx 用 JSX <Route> 声明，无法直接反射为数据结构
 * 2. 此表同时承载 icon/title 元数据，供标签栏、偏好、恢复时重建使用
 * 3. 本表是 path → 组件 的映射与「非菜单子页面」的命名兜底；菜单页标题一律以 /api/menu 为准
 *    （见 findSheetMeta），不再另立 ROUTE_LABELS/COMMAND_ITEMS 这类重复文案表（T02556）
 *
 * 维护约定：新增路由需同步 App.tsx + 此表；要进侧栏再在 config/menu_registry.yaml 注册
 */
export const sheetRegistry: SheetMeta[] = [
  { path: '/', title: t('sheets.dashboard'), icon: <DashboardOutlined />, component: lazyRetry(() => import('../../pages/Dashboard')) },
  { path: '/tasks', title: t('sheets.tasks'), icon: <UnorderedListOutlined />, component: lazyRetry(() => import('../../pages/Tasks/TaskList')) },
  { path: '/tasks/new', title: t('sheets.taskNew'), icon: <UnorderedListOutlined />, component: lazyRetry(() => import('../../pages/Tasks/TaskEditor')) },
  { path: '/tasks/:id', title: t('sheets.taskDetail'), icon: <UnorderedListOutlined />, component: lazyRetry(() => import('../../pages/Tasks/TaskDetail')) },
  { path: '/tasks/:id/edit', title: t('sheets.taskEdit'), icon: <UnorderedListOutlined />, component: lazyRetry(() => import('../../pages/Tasks/TaskEditor')) },
  { path: '/items', title: t('sheets.items'), icon: <ShoppingOutlined />, component: lazyRetry(() => import('../../pages/Items/ItemList')) },
  { path: '/orders', title: t('sheets.orders'), icon: <ThunderboltOutlined />, component: lazyRetry(() => import('../../pages/Orders/Orders')) },
  { path: '/evaluations', title: t('sheets.evaluations'), icon: <AuditOutlined />, component: lazyRetry(() => import('../../pages/Evaluations/index')) },
  { path: '/timeline', title: t('sheets.timeline'), icon: <FieldTimeOutlined />, component: lazyRetry(() => import('../../pages/Timeline')) },
  { path: '/logs', title: t('sheets.logs'), icon: <FileTextOutlined />, component: lazyRetry(() => import('../../pages/Logs/Logs')) },
  { path: '/logs/errors', title: t('sheets.errorLogs'), icon: <BugOutlined />, component: lazyRetry(() => import('../../pages/Logs/ErrorLogs')) },
  { path: '/config/price', title: t('sheets.priceStrategy'), icon: <DollarOutlined />, component: lazyRetry(() => import('../../pages/Config/PriceStrategy')) },
  { path: '/config/eval', title: t('sheets.evalRules'), icon: <SafetyCertificateOutlined />, component: lazyRetry(() => import('../../pages/Config/EvalRules')) },
  { path: '/config/notifier', title: t('sheets.notifier'), icon: <BellOutlined />, component: lazyRetry(() => import('../../pages/Config/NotifierChannels')) },
  { path: '/config/version', title: t('sheets.versionManager'), icon: <HistoryOutlined />, component: lazyRetry(() => import('../../pages/Config/VersionManager')) },
  { path: '/config/ai', title: t('sheets.aiService'), icon: <RobotOutlined />, component: lazyRetry(() => import('../../pages/Config/AIConfig')) },
  { path: '/config/search', title: t('sheets.searchConfig'), icon: <SearchOutlined />, component: lazyRetry(() => import('../../pages/Config/SearchConfig')) },
  { path: '/config/buyer', title: t('sheets.buyerStrategy'), icon: <AimOutlined />, component: lazyRetry(() => import('../../pages/Config/BuyerStrategy')) },
  { path: '/config/chatbot', title: t('sheets.chatbotConfig'), icon: <MessageOutlined />, component: lazyRetry(() => import('../../pages/Chatbot/Config')) },
  { path: '/maintenance', title: t('sheets.cleanup'), icon: <ClearOutlined />, component: lazyRetry(() => import('../../pages/Maintenance/Cleanup')) },
  { path: '/maintenance/db', title: t('sheets.database'), icon: <DatabaseOutlined />, component: lazyRetry(() => import('../../pages/Maintenance/DatabaseAdmin')) },
  // 向量库维护不再有独立页：入口收敛到「客服配置 › 向量库维护」Tab（T02577 D-9）
  { path: '/maintenance/tunnel', title: t('sheets.tunnel'), icon: <GlobalOutlined />, component: lazyRetry(() => import('../../pages/Maintenance/Tunnel')) },
  { path: '/batch-refresh', title: t('sheets.batchRefresh'), icon: <CloudDownloadOutlined />, component: lazyRetry(() => import('../../pages/Maintenance/BatchRefresh')) },
  { path: '/anticrawl', title: t('sheets.anticrawl'), icon: <ExperimentOutlined />, component: lazyRetry(() => import('../../pages/AntiCrawl')) },
  { path: '/price-dashboard', title: t('sheets.priceDashboard'), icon: <DollarOutlined />, component: lazyRetry(() => import('../../pages/PriceDashboard')) },
  { path: '/notifications', title: t('sheets.notifications'), icon: <BellOutlined />, component: lazyRetry(() => import('../../pages/Notifications')) },
  // 半自动模式确认抢单页：外部通知链接回链到此，需注册到 sheetRegistry
  // 否则 SheetWorkspace 不识别该路径，会显示"未打开任何页面"
  { path: '/confirm-buy', title: t('sheets.confirmBuy'), icon: <ThunderboltOutlined />, component: lazyRetry(() => import('../../pages/ConfirmBuy')) },
  { path: '/menu-admin', title: t('sheets.menuAdmin'), icon: <SettingOutlined />, component: lazyRetry(() => import('../../pages/MenuAdmin')) },
  { path: '/chatbot', title: t('sheets.chatbot'), icon: <MessageOutlined />, component: lazyRetry(() => import('../../pages/Chatbot')) },
  { path: '/about', title: t('sheets.about'), icon: <InfoCircleOutlined />, component: lazyRetry(() => import('../../pages/About')) },
  { path: '/export', title: t('sheets.export'), icon: <CloudDownloadOutlined />, component: lazyRetry(() => import('../../pages/Export')) },
  { path: '/help', title: t('sheets.help'), icon: <BlockOutlined />, component: lazyRetry(() => import('../../pages/Help')) },
  // 四期一级 IA（cf318f5）：App.tsx + cockpitNav 已注册但本表漏同步，
  // 工作区模式下 openSheet 返回 not_found、URL 回退到仪表盘（维护约定见上方注释）
  { path: '/opportunities', title: t('sheets.opportunities'), icon: <AimOutlined />, component: lazyRetry(() => import('../../pages/Opportunities/OpportunitiesPage')) },
  { path: '/price', title: t('sheets.price'), icon: <DollarOutlined />, component: lazyRetry(() => import('../../pages/PriceDashboard')) },
  { path: '/accounts', title: t('sheets.accounts'), icon: <SafetyCertificateOutlined />, component: lazyRetry(() => import('../../pages/Accounts/AccountMatrix')) },
  { path: '/inbox', title: t('sheets.inbox'), icon: <NotificationOutlined />, component: lazyRetry(() => import('../../pages/Inbox')) },
  { path: '/copilot', title: t('sheets.copilot'), icon: <RobotOutlined />, component: lazyRetry(() => import('../../pages/Chatbot')) },
  // T06801 设备配对页（FR-33）：menu_registry 已有入口，本表补注册
  { path: '/config/pairing', title: t('sheets.devicePairing'), icon: <SafetyCertificateOutlined />, component: lazyRetry(() => import('../../pages/Config/DevicePairing')) },
  // FR-30 提案审批中心（T06880）：列表/详情/一次性令牌确认
  { path: '/proposals', title: t('sheets.proposals'), icon: <AuditOutlined />, component: lazyRetry(() => import('../../pages/Proposals')) },
]

/**
 * 将 :param 模式路径转为正则，如 /tasks/:id → /^\/tasks\/[^/]+$/
 */
function pathToRegex(pattern: string): RegExp {
  // :param 匹配单个路径段（不含 /），避免 /tasks/123/edit 误匹配 /tasks/:id
  const re = pattern.replaceAll(/:[^/]+/g, '[^/]+')
  return new RegExp(`^${re}$`)
}

/**
 * 按 path 查找 sheet 元数据
 * 优先精确匹配，其次 :param 通配匹配
 *
 * query string 处理：传入 path 可能含 ?xxx=yyy（如 /confirm-buy?item_id=aaa），
 * 必须先剥离再匹配，否则注册表中的 /confirm-buy 无法匹配
 *
 * title 单源（T02556 / FR-B-4）：菜单页的标题取自 /api/menu 的 label 索引，本表 title 只作
 * 菜单尚未到达时的兜底与子页面（/tasks/:id 等非菜单页）的命名。
 */
export function findSheetMeta(path: string): SheetMeta | undefined {
  // 剥离 query string 与 hash，仅保留 pathname 部分用于匹配
  const pathname = path.split('?')[0].split('#')[0]
  // 1. 精确匹配
  const exact = sheetRegistry.find((s) => s.path === pathname)
  if (exact) {
    const menuLabel = menuLabelForPath(pathname)
    return menuLabel ? { ...exact, title: menuLabel } : exact
  }
  // 2. :param 通配匹配
  return sheetRegistry.find((s) => s.path.includes(':') && pathToRegex(s.path).test(pathname))
}
