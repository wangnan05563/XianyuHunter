/**
 * 401 登录落点（T02717）：SPA 挂在 /xianyu/ 下，移动端路由在 /xianyu/m/。
 * 手机上登录/退出必须回移动端登录页，否则会被甩到桌面版。
 *
 * 只认 /xianyu/m 与 /xianyu/m/...，不能用 startsWith('/xianyu/m')——
 * 否则 /xianyu/market、/xianyu/mobile-* 这类桌面路径会被误判成移动端。
 */
const SPA_PREFIX = '/xianyu'

export function isMobileAppPath(pathname: string): boolean {
  return pathname === `${SPA_PREFIX}/m` || pathname.startsWith(`${SPA_PREFIX}/m/`)
}

/** 401 时应跳转的登录页（含 SPA 前缀，浏览器原生跳转不走 basename） */
export function authLoginPath(pathname: string): string {
  return isMobileAppPath(pathname) ? `${SPA_PREFIX}/m/login` : `${SPA_PREFIX}/login`
}

/** 当前是否已在登录页：两个登录页都算，避免 401 在登录页自身反复跳转 */
export function isAuthLoginPath(pathname: string): boolean {
  return pathname === `${SPA_PREFIX}/login` || pathname === `${SPA_PREFIX}/m/login`
}

/**
 * 把浏览器地址栏里的 SPA 前缀去掉，得到 react-router 可用的站内路径。
 * BrowserRouter 已配置 basename="/xianyu"，navigate() 会再补一次前缀；
 * 若把 location.pathname 原样作为 redirect 回传，登录后就会跳到 /xianyu/xianyu。
 */
export function stripSpaPrefix(pathname: string): string {
  let path = pathname
  // 循环处理历史脏数据 /xianyu/xianyu（旧 401 redirect 未剥前缀导致），
  // 单次 replace 只能去掉一层，仍会落到不存在的 /xianyu 路由。
  while (path === SPA_PREFIX || path === `${SPA_PREFIX}/` || path.startsWith(`${SPA_PREFIX}/`)) {
    path = path === SPA_PREFIX || path === `${SPA_PREFIX}/` ? '/' : path.slice(SPA_PREFIX.length)
    if (path === '/') break
  }
  return path
}

/**
 * 桌面登录成功后的回跳地址：必须是同源站内路径，且已去掉 /xianyu 前缀。
 * 兼容历史 redirect=/xianyu/...、绝对 URL、登录页自身与外部 URL。
 */
export function desktopLoginRedirect(raw: string | null, origin: string): string {
  const fallback = '/'
  if (!raw) return fallback
  let target: URL
  try {
    target = new URL(raw, origin)
  } catch {
    return fallback
  }
  if (target.origin !== origin) return fallback
  if (!target.pathname.startsWith('/') || target.pathname.startsWith('//')) return fallback
  const path = stripSpaPrefix(target.pathname)
  // 剥离前缀后仍可能是 //host（如 /xianyu//evil.com），不能让 navigate 当成站外地址
  if (!path.startsWith('/') || path.startsWith('//')) return fallback
  if (path === '/login' || path === '/m/login') return fallback
  return path + target.search
}

/**
 * 移动端登录成功后的回跳地址：只接受同源的 /xianyu/m 路径。
 * 桌面路径会把手机用户带走，登录页自身会形成回环，外部 URL 则等于开放重定向——
 * 三类都退回移动端首页。
 */
export function mobileLoginRedirect(raw: string | null, origin: string): string {
  const fallback = `${SPA_PREFIX}/m/`
  if (!raw) return fallback
  try {
    const target = new URL(raw, origin)
    const sameOrigin = target.origin === origin
    if (sameOrigin && isMobileAppPath(target.pathname) && !isAuthLoginPath(target.pathname)) {
      return target.pathname + target.search
    }
  } catch {
    // 非法 URL（含 javascript: 等）：不猜，回首页
  }
  return fallback
}
