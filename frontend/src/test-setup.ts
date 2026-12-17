// Vitest 全局 setup：注册 jest-dom 匹配器，提供 DOM 断言能力
import '@testing-library/jest-dom/vitest'
import { expect } from 'vitest'
import * as matchers from '@testing-library/jest-dom/matchers'

// 线程池复用 worker 时，确保每个测试文件上下文都重新注册 jest-dom 匹配器
expect.extend(matchers)

// Node 24 + jsdom 兼容：undici 的 Request 只接受同实现的 AbortSignal，而 jsdom 环境下
// AbortController/AbortSignal 来自 jsdom 自身实现。React Router 数据路由 navigate 时
// 会 new Request(url, { signal })，传入 jsdom signal 会抛
// "RequestInit: Expected signal to be an instance of AbortSignal" 导致路由跳转失败。
// 测试环境里 Request 不使用外部 signal（测试不依赖中止导航），不影响业务代码。
const nativeRequest = globalThis.Request
if (typeof nativeRequest === 'function') {
  const CompatRequest = function (input: RequestInfo | URL, init?: RequestInit): Request {
    if (init?.signal) {
      const rest: RequestInit = { ...init }
      delete rest.signal
      return new nativeRequest(input, rest)
    }
    return new nativeRequest(input, init)
  } as unknown as typeof Request
  CompatRequest.prototype = nativeRequest.prototype
  globalThis.Request = CompatRequest
}

// jsdom 未实现 matchMedia，而 TipButton 通过它判断"是否可 hover 的粗指针设备"
// （移动端长按提示 vs 桌面端 hover 提示）。缺失会导致渲染 TipButton 的组件
// 抛出 "matchMedia is not a function"。这里补一个最小实现，让其返回不可 hover，
// 走桌面端 hover 分支即可，断言不依赖触摸行为。
if (typeof globalThis.matchMedia !== 'function') {
  Object.defineProperty(globalThis, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  })
}
