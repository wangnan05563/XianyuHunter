import { Routes, Route, Navigate } from 'react-router-dom'
import { Suspense, useEffect, useRef, type ReactNode } from 'react'
import { App as AntdApp, Spin } from 'antd'
import MainLayout from './components/layout/MainLayout'
import { ErrorBoundary } from './components/ErrorBoundary'
import { lazyRetry, LazyErrorBoundary } from './utils/lazyRetry'
import ReloadPrompt from './components/ReloadPrompt'
import { useMobileDetect } from './mobile/hooks/useMobileDetect'
import { mobileEntryTarget } from './utils/mobileEntry'
import MobileRoutes from './mobile/routes'

// 路由懒加载：按需加载页面组件，减小首屏 bundle 体积
// 使用 lazyRetry 包装：网络抖动或部署时 chunk 失效可自动重试，避免白屏
const Login = lazyRetry(() => import('./pages/Login'))
const Dashboard = lazyRetry(() => import('./pages/Dashboard'))
const TaskList = lazyRetry(() => import('./pages/Tasks/TaskList'))
const TaskEditor = lazyRetry(() => import('./pages/Tasks/TaskEditor'))
const TaskDetail = lazyRetry(() => import('./pages/Tasks/TaskDetail'))
const ItemList = lazyRetry(() => import('./pages/Items/ItemList'))
// 四期机会中心：统一机会队列（排序可解释、状态流、保存视图）
const OpportunitiesPage = lazyRetry(() => import('./pages/Opportunities/OpportunitiesPage'))
const Orders = lazyRetry(() => import('./pages/Orders/Orders'))
const Evaluations = lazyRetry(() => import('./pages/Evaluations/index'))
const Timeline = lazyRetry(() => import('./pages/Timeline'))
const Logs = lazyRetry(() => import('./pages/Logs/Logs'))
const ErrorLogs = lazyRetry(() => import('./pages/Logs/ErrorLogs'))
const PriceStrategy = lazyRetry(() => import('./pages/Config/PriceStrategy'))
const EvalRules = lazyRetry(() => import('./pages/Config/EvalRules'))
const NotifierChannels = lazyRetry(() => import('./pages/Config/NotifierChannels'))
// FR-33 设备配对（T06801）：桌面生成一次性配对码 + 已配对设备管理
const DevicePairing = lazyRetry(() => import('./pages/Config/DevicePairing'))
const VersionManager = lazyRetry(() => import('./pages/Config/VersionManager'))
const AIConfig = lazyRetry(() => import('./pages/Config/AIConfig'))
const Maintenance = lazyRetry(() => import('./pages/Maintenance/Cleanup'))
const DatabaseAdmin = lazyRetry(() => import('./pages/Maintenance/DatabaseAdmin'))
const BatchRefresh = lazyRetry(() => import('./pages/Maintenance/BatchRefresh'))
const Tunnel = lazyRetry(() => import('./pages/Maintenance/Tunnel'))
const SearchConfig = lazyRetry(() => import('./pages/Config/SearchConfig'))
const BuyerStrategy = lazyRetry(() => import('./pages/Config/BuyerStrategy'))
const Onboarding = lazyRetry(() => import('./pages/Onboarding'))
const AntiCrawl = lazyRetry(() => import('./pages/AntiCrawl'))
const Help = lazyRetry(() => import('./pages/Help'))
// 关于菜单：系统元信息 + 文档资源统一入口（独立路由，与 /help 同级）
const About = lazyRetry(() => import('./pages/About'))
// 智能客服模块：对话主页 + 配置页
const Chatbot = lazyRetry(() => import('./pages/Chatbot'))
const ChatbotConfig = lazyRetry(() => import('./pages/Chatbot/Config'))
// 菜单管理页：用户级菜单可见性/排序配置（MU5）
const MenuAdmin = lazyRetry(() => import('./pages/MenuAdmin'))
// 通知中心：系统通知的列表/标记已读/删除
const Notifications = lazyRetry(() => import('./pages/Notifications'))
// 行动中心：五类来源统一收件箱（FR-22），与旧通知中心并存，旧路由继续可达
const Inbox = lazyRetry(() => import('./pages/Inbox'))
// FR-15 账号矩阵：/accounts「账号与风控」一级入口的主体视图（旧风控中心保留在 /anticrawl）
const AccountMatrix = lazyRetry(() => import('./pages/Accounts/AccountMatrix'))
// 半自动模式确认抢单页：外部通知点击链接后到达，复用 manual-takeover 接口
const ConfirmBuy = lazyRetry(() => import('./pages/ConfirmBuy'))
// 价格行情看板 + 数据导出：menu_registry.yaml 已注册、sheetRegistry 已收录，
// 此前缺 Route 导致 URL 落到兜底分支被静默送回首页（T02584/FR-A-2）
const PriceDashboard = lazyRetry(() => import('./pages/PriceDashboard'))
const Export = lazyRetry(() => import('./pages/Export'))
// FR-30 提案审批中心（T06880）：列表/详情 diff/一次性令牌确认/拒绝
const Proposals = lazyRetry(() => import('./pages/Proposals'))
// 未知路由的显式落点（替代静默 Navigate to="/"）
const NotFound = lazyRetry(() => import('./pages/NotFound'))

// 全局 fallback 加载组件：懒加载页面未就绪时展示
function PageLoading() {
  return (
    <div style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', height: '100%', minHeight: 200 }}>
      <Spin size="large" />
    </div>
  )
}

// 统一包裹懒加载组件的 Suspense 边界
// 关键修复：在外层包一层 LazyErrorBoundary，捕获 chunk 加载失败错误，
// 避免 Suspense 无法捕获同步错误导致白屏
function LazyRoute({ children }: { readonly children: ReactNode }) {
  return (
    <LazyErrorBoundary>
      <Suspense fallback={<PageLoading />}>{children}</Suspense>
    </LazyErrorBoundary>
  )
}

export default function App() {
  const isMobile = useMobileDetect()

  // 移动端 UA / 窄屏进入桌面路径时，整页切到 /m/*
  // 路径检测必须带 /xianyu 前缀：SPA 挂载在 /xianyu/ 下（BrowserRouter basename="/xianyu"）
  // S7764：用 globalThis 替代 window
  //
  // T06806：窄屏首屏进入 / 时，用 <Navigate> 客户端跳转会停在 /m/ 且 #root 为空
  // （只有重新加载文档才恢复），实测 390px 必现白屏。改为整页 replace：走到
  // /xianyu/m/ 时浏览器重新加载文档，与直接访问 /m/ 的路径完全一致，已验证可用。
  // 只在跨过断点时触发（桌面缩窗到 <=600px 会重载一次），换取移动端不再白屏。
  //
  // 判定下沉到 utils/mobileEntry：startsWith('/xianyu/m') 会把 /maintenance、
  // /menu-admin 误判成移动端路径，手机打开这两页会留在桌面布局里。
  const mobileTarget = mobileEntryTarget(
    isMobile,
    globalThis.location.pathname,
    globalThis.location.search,
    globalThis.location.hash,
  )
  const redirectedRef = useRef(false)
  useEffect(() => {
    // StrictMode 下 effect 会跑两次；replace 同一 URL 虽幂等，但会打断第一次加载，
    // 用 ref 保证每次挂载只跳一次。同时把跳转移出渲染体：render 里做导航副作用
    // 在并发渲染/重复渲染下不可控。
    if (mobileTarget === null || redirectedRef.current) return
    redirectedRef.current = true
    globalThis.location.replace(mobileTarget)
  }, [mobileTarget])

  if (mobileTarget !== null) return null

  return (
    <ErrorBoundary>
      {/* AntdApp 提供 App.useApp() 上下文，让 ReloadPrompt 能用主题化的 notification */}
      <AntdApp>
        <Routes>
          {/* 登录页独立路由，不嵌套在 MainLayout 中 */}
          <Route path="/login" element={<LazyRoute><Login /></LazyRoute>} />
          {/* 引导页独立路由，不嵌套在 MainLayout 中 */}
          <Route path="/onboarding" element={<LazyRoute><Onboarding /></LazyRoute>} />
          <Route path="/" element={<MainLayout />}>
            {/* 四期一级 IA：总览 / 机会 / 任务 / 价格 / 账号 / 行动 / AI 副驾。
                旧路径不删除，全部继续可达；新路径先承接既有能力，后续任务逐页替换。 */}
            <Route index element={<LazyRoute><Dashboard /></LazyRoute>} />
            <Route path="overview" element={<Navigate to="/" replace />} />
            <Route path="dashboard" element={<Navigate to="/" replace />} />
            <Route path="opportunities" element={<LazyRoute><OpportunitiesPage /></LazyRoute>} />
            <Route path="price" element={<LazyRoute><PriceDashboard /></LazyRoute>} />
            <Route path="accounts" element={<LazyRoute><AccountMatrix /></LazyRoute>} />
            <Route path="inbox" element={<LazyRoute><Inbox /></LazyRoute>} />
            <Route path="copilot" element={<LazyRoute><Chatbot /></LazyRoute>} />
            <Route path="tasks" element={<LazyRoute><TaskList /></LazyRoute>} />
            <Route path="tasks/new" element={<LazyRoute><TaskEditor /></LazyRoute>} />
            <Route path="tasks/:id/edit" element={<LazyRoute><TaskEditor /></LazyRoute>} />
            <Route path="tasks/:id" element={<LazyRoute><TaskDetail /></LazyRoute>} />
            <Route path="items" element={<LazyRoute><ItemList /></LazyRoute>} />
            <Route path="orders" element={<LazyRoute><Orders /></LazyRoute>} />
            <Route path="evaluations" element={<LazyRoute><Evaluations /></LazyRoute>} />
            <Route path="timeline" element={<LazyRoute><Timeline /></LazyRoute>} />
            <Route path="price-dashboard" element={<LazyRoute><PriceDashboard /></LazyRoute>} />
            <Route path="export" element={<LazyRoute><Export /></LazyRoute>} />
            <Route path="proposals" element={<LazyRoute><Proposals /></LazyRoute>} />
            <Route path="logs" element={<LazyRoute><Logs /></LazyRoute>} />
            <Route path="logs/errors" element={<LazyRoute><ErrorLogs /></LazyRoute>} />
            <Route path="config/price" element={<LazyRoute><PriceStrategy /></LazyRoute>} />
            <Route path="config/eval" element={<LazyRoute><EvalRules /></LazyRoute>} />
            <Route path="config/notifier" element={<LazyRoute><NotifierChannels /></LazyRoute>} />
            <Route path="config/pairing" element={<LazyRoute><DevicePairing /></LazyRoute>} />
            <Route path="config/version" element={<LazyRoute><VersionManager /></LazyRoute>} />
            <Route path="config/ai" element={<LazyRoute><AIConfig /></LazyRoute>} />
            <Route path="config/search" element={<LazyRoute><SearchConfig /></LazyRoute>} />
            <Route path="config/buyer" element={<LazyRoute><BuyerStrategy /></LazyRoute>} />
            <Route path="maintenance" element={<LazyRoute><Maintenance /></LazyRoute>} />
            <Route path="maintenance/db" element={<LazyRoute><DatabaseAdmin /></LazyRoute>} />
            {/* 向量库维护已收敛到「客服配置 › 向量库维护」Tab（T02577 D-9 裁决），旧链接跳到该页 */}
            <Route path="maintenance/vector" element={<Navigate to="/config/chatbot?tab=vector-admin" replace />} />
            <Route path="maintenance/tunnel" element={<LazyRoute><Tunnel /></LazyRoute>} />
            <Route path="batch-refresh" element={<LazyRoute><BatchRefresh /></LazyRoute>} />
            <Route path="anticrawl" element={<LazyRoute><AntiCrawl /></LazyRoute>} />
            {/* 菜单管理：用户级菜单可见性/排序配置（MU5） */}
            <Route path="menu-admin" element={<LazyRoute><MenuAdmin /></LazyRoute>} />
            {/* 通知中心：系统通知列表与已读管理 */}
            <Route path="notifications" element={<LazyRoute><Notifications /></LazyRoute>} />
            {/* 半自动模式确认抢单：通知链接回链到本页 */}
            <Route path="confirm-buy" element={<LazyRoute><ConfirmBuy /></LazyRoute>} />
            {/* 智能客服：对话主页 + 配置页（含知识库管理） */}
            <Route path="chatbot" element={<LazyRoute><Chatbot /></LazyRoute>} />
            <Route path="config/chatbot" element={<LazyRoute><ChatbotConfig /></LazyRoute>} />
            {/* 帮助文档、关于：与其他菜单一致，在 SheetWorkspace 内显示 */}
            <Route path="help" element={<LazyRoute><Help /></LazyRoute>} />
            <Route path="about" element={<LazyRoute><About /></LazyRoute>} />
          </Route>
          {/* 移动端路由组 */}
          <Route path="/m/*" element={<MobileRoutes />} />
          {/* 未知路由：显式 404 落点。此前这里是嵌套兜底 <Navigate to="/" replace/>，
              会把任何手敲/失效链接静默送回首页，用户无从判断是点错了还是程序坏了 */}
          <Route path="*" element={<LazyRoute><NotFound /></LazyRoute>} />
        </Routes>
        {/* O-12-26 PWA 更新/离线就绪提示，放在 AntdApp 内以使用主题 notification */}
        <ReloadPrompt />
      </AntdApp>
    </ErrorBoundary>
  )
}
