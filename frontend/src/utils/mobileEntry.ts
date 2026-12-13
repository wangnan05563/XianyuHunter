/**
 * 移动端入口判定（T06806 收口）：窄屏/手机从桌面路径进入时切换到 /xianyu/m/。
 *
 * 为什么不能直接用 startsWith('/xianyu/m')：
 * /xianyu/maintenance、/xianyu/menu-admin 也以该前缀开头，会被误判成「已在移动端」，
 * 于是手机打开维护页/菜单管理页时留在桌面布局里。判断必须精确到路径段，
 * 复用 authRedirect 的 isMobileAppPath（已有单测钉住 /xianyu/market 不被误判）。
 */
import { isAuthLoginPath, isMobileAppPath } from './authRedirect'

const SPA_PREFIX = '/xianyu'

/** 是否需要整页切到移动端应用 */
export function shouldRedirectToMobile(isMobile: boolean, pathname: string): boolean {
  return mobileEntryTarget(isMobile, pathname, '', '') !== null
}

/** 整页切换目标：保留查询与 hash，避免深链参数在跳转时丢失 */
export function mobileEntryPath(search = '', hash = ''): string {
  return `${SPA_PREFIX}/m/${search}${hash}`
}

/**
 * 计算窄屏入口应落到的整页 URL；null 表示无需跳转。
 * 桌面登录页在手机上改落移动端登录页：移动端登录支持 Cookie 导入，
 * 停在桌面登录页会被表单宽度和移动端路由的 401 逻辑来回拉扯。
 */
export function mobileEntryTarget(
  isMobile: boolean, pathname: string, search = '', hash = '',
): string | null {
  if (!isMobile) return null
  if (isMobileAppPath(pathname)) return null
  if (pathname === `${SPA_PREFIX}/login`) {
    return `${SPA_PREFIX}/m/login${search}${hash}`
  }
  // 其余登录页（/xianyu/m/login）已在移动端，不跳
  if (isAuthLoginPath(pathname)) return null
  return mobileEntryPath(search, hash)
}
