/* 四期设计系统：品牌令牌唯一来源。
 * 与 docs/assets/brand/xianyu-hunter-brand.json 对齐；CSS 侧变量见 tokens.css。
 * 组件与主题配置只允许从这里取色/取尺寸，避免散落硬编码。
 */

export const brand = {
  primary: '#FF6200',
  hover: '#FF8533',
  ink: '#A33D00',
  action: '#C2410C',
  onPrimary: '#262626',
  soft: '#FFF2E8',
} as const

export const status = {
  success: '#0B996B',
  warning: '#B45309',
  danger: '#D92D20',
  info: '#2563EB',
} as const

export const lightPalette = {
  bg: '#F4F1EC',
  surface: '#FFFFFF',
  surfaceAlt: '#FAF8F4',
  surfaceStrong: '#F0EBE3',
  text: '#201D19',
  textSecondary: '#5E574E',
  textMuted: '#6F675C',
  line: '#E7E1D8',
  lineStrong: '#D2C9BC',
  rowHover: '#FFF2E8',
  brandSoft: '#FFF2E8',
  brandOnSoft: '#A33D00',
  brandInk: '#A33D00',
  shadow: '0 1px 2px rgba(32, 29, 25, 0.04), 0 8px 24px rgba(32, 29, 25, 0.06)',
  shadowStrong: '0 16px 40px rgba(32, 29, 25, 0.12)',
} as const

export const darkPalette = {
  bg: '#0F0E0C',
  surface: '#1A1815',
  surfaceAlt: '#211E1A',
  surfaceStrong: '#29251F',
  text: 'rgba(255, 255, 255, 0.90)',
  textSecondary: 'rgba(255, 255, 255, 0.72)',
  textMuted: 'rgba(255, 255, 255, 0.68)',
  line: '#302C26',
  lineStrong: '#433D34',
  rowHover: 'rgba(255, 98, 0, 0.12)',
  brandSoft: 'rgba(255, 98, 0, 0.16)',
  brandOnSoft: '#FFB27A',
  brandInk: '#FFB27A',
  shadow: '0 1px 2px rgba(0, 0, 0, 0.36), 0 8px 24px rgba(0, 0, 0, 0.28)',
  shadowStrong: '0 16px 40px rgba(0, 0, 0, 0.46)',
} as const

export const fontSize = {
  xs2: '10px',
  xs: '11px',
  sm: '12px',
  md: '14px',
  lg: '16px',
  xl: '20px',
  xl2: '28px',
} as const

export const radius = {
  sm: '6px',
  md: '8px',
  lg: '12px',
  xl: '16px',
  pill: '999px',
} as const

export const spacing = {
  xxs: '4px',
  xs: '8px',
  sm: '12px',
  md: '16px',
  lg: '20px',
  xl: '24px',
  xxl: '32px',
} as const

export const motion = {
  fast: '120ms',
  base: '180ms',
  slow: '280ms',
  ease: 'cubic-bezier(.2,.8,.2,1)',
} as const

export const typography = {
  family: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'PingFang SC', 'Microsoft YaHei', sans-serif",
  mono: "'SFMono-Regular', Consolas, 'Liberation Mono', Menlo, monospace",
} as const
