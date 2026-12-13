// frontend/src/utils/__tests__/mobileEntry.test.ts
// T06806：窄屏入口判定必须精确到 /xianyu/m 路径段。
// 旧实现 startsWith('/xianyu/m') 会把 /maintenance、/menu-admin 一并吞掉，
// 手机打开这两页会留在桌面布局；这里把边界钉死。
import { describe, expect, it } from 'vitest'
import { mobileEntryPath, mobileEntryTarget, shouldRedirectToMobile } from '../mobileEntry'

describe('shouldRedirectToMobile', () => {
  it('已在移动端路由时不再跳转', () => {
    for (const path of ['/xianyu/m', '/xianyu/m/', '/xianyu/m/tasks', '/xianyu/m/orders/o1']) {
      expect(shouldRedirectToMobile(true, path), path).toBe(false)
    }
  })

  it('移动端登录页不跳；桌面登录页改落移动端登录页', () => {
    expect(shouldRedirectToMobile(true, '/xianyu/m/login')).toBe(false)
    expect(shouldRedirectToMobile(true, '/xianyu/login')).toBe(true)
    expect(mobileEntryTarget(true, '/xianyu/login', '?redirect=%2F', '')).toBe(
      '/xianyu/m/login?redirect=%2F',
    )
  })

  it('前缀相近的桌面路径不能被误判成移动端', () => {
    for (const path of ['/xianyu/maintenance', '/xianyu/maintenance/db', '/xianyu/menu-admin', '/xianyu/market']) {
      expect(shouldRedirectToMobile(true, path), path).toBe(true)
    }
  })

  it('桌面路径在窄屏下跳转，宽屏不跳', () => {
    expect(shouldRedirectToMobile(true, '/xianyu/tasks')).toBe(true)
    expect(shouldRedirectToMobile(true, '/xianyu/')).toBe(true)
    expect(shouldRedirectToMobile(false, '/xianyu/tasks')).toBe(false)
    expect(mobileEntryTarget(false, '/xianyu/tasks', '', '')).toBeNull()
  })
})

describe('mobileEntryPath', () => {
  it('保留查询与 hash，深链参数不被吞掉', () => {
    expect(mobileEntryPath()).toBe('/xianyu/m/')
    expect(mobileEntryPath('?code=ABCD', '#top')).toBe('/xianyu/m/?code=ABCD#top')
  })

  it('mobileEntryTarget 把查询与 hash 带进目标地址', () => {
    expect(mobileEntryTarget(true, '/xianyu/tasks', '?task=t1', '#log')).toBe(
      '/xianyu/m/?task=t1#log',
    )
  })
})
