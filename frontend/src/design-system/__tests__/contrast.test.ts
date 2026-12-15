/* T06806 / NFR-10：品牌色与前景色的 WCAG 2.1 对比度守卫。
 * 背景：ax 的 color-contrast 检查对 background-image（品牌渐变）直接跳过，
 * 导致"橙底白字 CTA"这类真实不达标（3.0:1）长期漏检。这里用 token 组合直接算比例，
 * 把"深色前景"的口径固化进单测，避免后续调色时回退。 */
import { describe, expect, it } from 'vitest'
import { brand, lightPalette, darkPalette } from '../tokens'

/** 相对亮度（WCAG 2.1 定义） */
function luminance(hex: string): number {
  const h = hex.replace('#', '')
  const rgb = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255)
  const lin = rgb.map((c) => (c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)))
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
}

function contrast(fg: string, bg: string): number {
  const a = luminance(fg)
  const b = luminance(bg)
  const [hi, lo] = a >= b ? [a, b] : [b, a]
  return (hi + 0.05) / (lo + 0.05)
}

describe('品牌色对比度（AA 普通文本 ≥ 4.5:1）', () => {
  it('品牌 CTA 深色前景在渐变起点/终点都达标', () => {
    expect(contrast(brand.onPrimary, brand.primary)).toBeGreaterThanOrEqual(4.5)
    expect(contrast(brand.onPrimary, brand.hover)).toBeGreaterThanOrEqual(4.5)
  })

  it('品牌深色（ink）作为浅底上的文字色达标', () => {
    expect(contrast(brand.ink, '#FFFFFF')).toBeGreaterThanOrEqual(4.5)
    expect(contrast(brand.ink, brand.soft)).toBeGreaterThanOrEqual(4.5)
  })

  it('菜单选中态（浅色/深色主题）文字与底色达标', () => {
    expect(contrast(lightPalette.brandOnSoft, lightPalette.brandSoft)).toBeGreaterThanOrEqual(4.5)
    expect(contrast(darkPalette.brandOnSoft, darkPalette.surface)).toBeGreaterThanOrEqual(4.5)
  })

  it('品牌橙直接当正文色不达标（记录为反例，防止回退）', () => {
    expect(contrast(brand.primary, '#FFFFFF')).toBeLessThan(4.5)
  })
})