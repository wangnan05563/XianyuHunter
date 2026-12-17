import { zhCN } from './zh-CN'

export type Locale = 'zh-CN'

export const DEFAULT_LOCALE: Locale = 'zh-CN'

export const messages: Record<Locale, typeof zhCN> = {
  'zh-CN': zhCN,
}

function lookup(dict: unknown, key: string): unknown {
  return key.split('.').reduce<unknown>((node, part) => {
    if (!node || typeof node !== 'object') return undefined
    return (node as Record<string, unknown>)[part]
  }, dict)
}

/**
 * 按点分 key 取文案；未命中时返回 key 本身，便于开发期发现漏配。
 * 支持 `{name}` 插值，为后续 i18n 框架保留最小接口。
 */
export function t(key: string, vars?: Record<string, string | number>, locale: Locale = DEFAULT_LOCALE): string {
  const value = lookup(messages[locale], key)
  if (typeof value !== 'string') return key
  if (!vars) return value
  return value.replaceAll(/\{(\w+)\}/g, (_, name: string) => String(vars[name] ?? `{${name}}`))
}

export { zhCN } from './zh-CN'
