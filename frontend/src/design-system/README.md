# 四期设计系统

品牌令牌唯一来源：`tokens.ts` / `tokens.css`，与 `docs/assets/brand/xianyu-hunter-brand.json` 对齐。
Ant Design 主题由 `createAntdTheme(isDark)` 统一生成，暗色不是简单反色。

## 组件边界

| 组件 | 覆盖 | 说明 |
|---|---|---|
| `DsButton` | 按钮 | 保留 AntD 加载/禁用/键盘能力，统一品牌圆角与 focus ring |
| `DsCard` | 卡片 | 标题、说明、右侧操作、正文四段结构 |
| `DsField` | 表单字段 | 统一标签色与间距，校验仍由 AntD Form 承担 |
| `DsTable` | 表格 | 统一表头、行 hover、圆角与暗色边框 |
| `DsChart` | 走势图 | 少于 2 个样本显示“样本不足”，不生成假曲线 |
| `DsEmptyState` | 空态 | 区分无数据 / 筛选无结果 / 加载失败 / 无权限 |
| `DsStatus` | 状态徽标 | 颜色 + 文字双编码，不单靠颜色 |

## 约束

- 新组件不写十六进制色值，只消费 `--ds-*` 或 `theme.useToken()`。
- 暗色变量必须同步维护；`prefers-reduced-motion` 下动效降为 0.01ms。
- 旧页面继续使用 `--xh-*`，迁移期两套令牌并存，不互相覆盖。
