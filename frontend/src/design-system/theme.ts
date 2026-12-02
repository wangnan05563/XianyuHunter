/* 四期设计系统：Ant Design 主题适配。
 * 暗色必须显式给 surface/text/border，避免 darkAlgorithm 与品牌暖色脱节。
 */

import { theme, type ThemeConfig } from 'antd'
import { brand, darkPalette, lightPalette, motion, status, typography } from './tokens'

export function createAntdTheme(isDark: boolean): ThemeConfig {
  const palette = isDark ? darkPalette : lightPalette

  return {
    algorithm: isDark ? theme.darkAlgorithm : theme.defaultAlgorithm,
    token: {
      colorPrimary: brand.primary,
      colorPrimaryText: palette.brandInk,
      colorPrimaryTextActive: palette.brandInk,
      colorLink: palette.brandInk,
      colorLinkHover: palette.brandInk,
      colorLinkActive: palette.brandInk,
      colorSuccess: status.success,
      colorWarning: status.warning,
      colorError: status.danger,
      colorInfo: status.info,
      colorBgLayout: palette.bg,
      colorBgContainer: palette.surface,
      colorBgElevated: palette.surfaceAlt,
      colorText: palette.text,
      colorTextSecondary: palette.textSecondary,
      colorTextTertiary: palette.textMuted,
      colorTextPlaceholder: palette.textMuted,
      colorBorder: palette.line,
      colorBorderSecondary: palette.lineStrong,
      borderRadius: 8,
      borderRadiusLG: 12,
      borderRadiusSM: 6,
      fontFamily: typography.family,
      fontSize: 14,
      fontSizeSM: 12,
      fontSizeLG: 16,
      controlHeight: 36,
      controlHeightLG: 44,
      boxShadow: palette.shadow,
      boxShadowSecondary: palette.shadowStrong,
      motionDurationFast: '0.12s',
      motionDurationMid: '0.18s',
      motionDurationSlow: '0.28s',
      motionEaseInOut: motion.ease,
    },
    components: {
      Card: {
        paddingLG: 20,
        headerHeight: 56,
        headerFontSize: 15,
        borderRadiusLG: 16,
      },
      Menu: {
        itemHeight: 44,
        iconSize: 16,
        activeBarBorderWidth: 0,
        itemBg: palette.surface,
        subMenuItemBg: palette.surface,
        itemSelectedBg: palette.brandSoft,
        itemSelectedColor: palette.brandOnSoft,
      },
      Statistic: {
        titleFontSize: 13,
        contentFontSize: 28,
      },
      Table: {
        headerBg: palette.surfaceAlt,
        headerColor: palette.text,
        rowHoverBg: palette.rowHover,
        borderColor: palette.line,
        headerBorderRadius: 8,
      },
      Button: {
        primaryColor: brand.onPrimary,
        primaryShadow: 'none',
        defaultShadow: 'none',
        borderRadius: 8,
        fontWeight: 600,
      },
      Switch: {
        colorPrimary: brand.action,
        colorTextQuaternary: '#6F675C',
        colorTextTertiary: '#595959',
      },
      Empty: {
        colorTextDescription: palette.textMuted,
      },
      Modal: {
        borderRadiusLG: 16,
      },
      Drawer: {
        colorBgElevated: palette.surface,
      },
    },
  }
}
