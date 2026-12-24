import axios, { AxiosInstance } from 'axios'
import { API_BASE } from '../utils/apiBase'
import { authLoginPath, isAuthLoginPath, stripSpaPrefix } from '../utils/authRedirect'
import { noteRateLimit } from '../utils/rateLimit'

// Axios 实例：自动携带认证凭证
// baseURL 必须带上 SPA 部署子路径（/xianyu/），否则域名模式下 /api/* 落到根路径被代理拦截
const client: AxiosInstance = axios.create({
  baseURL: API_BASE,
  timeout: 30000,
  withCredentials: true,
})

// 请求拦截器：附加 Bearer Token
client.interceptors.request.use((config) => {
  const token = localStorage.getItem('xh_token')
  if (token) {
    config.headers.Authorization = `Bearer ${token}`
  }
  return config
})

// 401 跳转防抖标记：避免并发请求同时返回 401 时触发多次跳转，
// 多次 location.href 跳转会在渲染过程中断页面，可能造成白屏
let isRedirecting = false

// 响应拦截器：认证 401 自动跳转登录页
// 为什么区分 detail：业务逻辑（如采集 cookie 失效）也可能返回 401，
// 但只有认证中间件返回 {"detail":"Unauthorized"} 才是真正的 token 失效，
// 业务 401 由调用方 catch 自行处理（如显示错误提示），不应跳转登录页
client.interceptors.response.use(
  (response) => response,
  (error) => {
    // 远程限流：记录 Retry-After 冷却窗口，供各轮询器暂停并等待配额恢复。
    if (error.response?.status === 429) {
      const headers = error.response.headers
      const retryAfter = headers?.get?.('retry-after') ?? headers?.['retry-after']
      noteRateLimit(retryAfter)
    }
    const isAuthUnauthorized =
      error.response?.status === 401 &&
      error.response?.data?.detail === 'Unauthorized'
    if (isAuthUnauthorized) {
      localStorage.removeItem('xh_token')
      // 避免在登录页本身触发跳转（防止死循环）
      // 路径匹配必须带 /xianyu 前缀：SPA 挂载在 /xianyu/ 下（vite base + BrowserRouter basename）
      const { pathname } = globalThis.location
      // redirect 交给 react-router 的 navigate() 使用，必须先剥掉 basename=/xianyu，
      // 否则登录后 navigate('/xianyu') 会被再次拼接成 /xianyu/xianyu（页面不存在）。
      const currentPath = stripSpaPrefix(pathname) + globalThis.location.search
      // T02717：移动端（/xianyu/m/*）401 回移动端登录页，不再甩到桌面版
      const isLoginPage = isAuthLoginPath(pathname)
      if (!isLoginPage && !isRedirecting) {
        isRedirecting = true
        // 保存当前路径，登录后跳转回来
        const redirect = encodeURIComponent(currentPath)
        // 使用 replace 避免在历史记录中留下当前页面，
        // 防止用户后退回到已失效的认证态页面
        // 浏览器原生跳转不走 react-router，不会自动补 basename 前缀，
        // 所以登录路径必须由 authLoginPath 给出完整 /xianyu 前缀
        globalThis.location.replace(`${authLoginPath(pathname)}?redirect=${redirect}`)
      }
    }
    return Promise.reject(error)
  },
)

export default client
