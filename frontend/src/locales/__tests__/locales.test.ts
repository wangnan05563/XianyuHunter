import { describe, expect, it } from 'vitest'
import { messages, t } from '../index'

describe('locales zh-CN（T06904 / NFR-14）', () => {
  it('按点分 key 返回集中层文案', () => {
    expect(t('dashboard.title')).toBe('仪表盘')
    expect(t('nav.opportunities.label')).toBe('机会中心')
    expect(t('sheets.inbox')).toBe('行动中心')
  })

  it('未命中时回显 key，便于发现漏配', () => {
    expect(t('dashboard.not.exists')).toBe('dashboard.not.exists')
  })

  it('支持 {name} 插值', () => {
    expect(t('common.greeting', { name: '闲鱼' })).toBe('你好，闲鱼')
    expect(t('common.greeting')).toBe('你好，{name}')
  })

  it('语言字典可扩展且保持同构', () => {
    expect(messages['zh-CN']).toBeDefined()
    expect(messages['zh-CN'].dashboard.title).toBe('仪表盘')
  })
})
