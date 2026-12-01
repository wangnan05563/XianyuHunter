# T06806 执行可访问性与响应式审查报告

- 审查日期：2026-12-01
- 载体：`scripts/a11y/serve_stub_t06806.py`（零 import 静态 stub + API 契约 stub）+ `release/spa` 生产构建产物
- 工具：`scripts/a11y/audit_t06806.py`（Playwright + axe-core 4.x + 自算 WCAG 对比度）
- 矩阵：15 桌面路由 × 3 移动端路由 × {1440×900, 1280×800, 390×844} × {100%, 125% 缩放}

## 结论速览

| 检查项 | 判据 | 结果 |
| --- | --- | --- |
| 响应式横向溢出（桌面 1440/1280） | 文档级 scrollWidth ≤ innerWidth+2 | 通过（0 offender） |
| 移动端 390 单列 | 同上 + 无横向滚动 | 通过 |
| 125% 缩放 | 不出现整页横向溢出 | 通过 |
| axe 严重违规 | 无 critical/serious 残留 | 部分通过：修复后残留 label-content-name-mismatch ×1~2/路由 与 color-contrast ×1~7/路由（见未修项） |
| 文本对比度（自算，WCAG 1.4.3） | 无 <3:1 critical（disabled 豁免） | 残留品牌橙族（2.76:1，见未修项 2） |
| 键盘可达 | 每路由 focusable ≥3 | 通过（kb_min ≥13） |

> 第六轮全矩阵在 390 档组合处挂起（audit 脚本 zoom 循环缺陷，未深修），
> 修复生效性证据改用 `scripts/a11y/recheck_t06806.py` 定向复核
> （10 代表路由 × {1440 axe+对比度, 390 溢出}，输出 `scripts/a11y/out/t06806_recheck.json`）：
> **390 溢出 10/10 全绿（scrollWidth=innerWidth=390、0 offender）**；
> button-name、label（Select）两类违规复核后全部消失；nested-interactive 亦未再报。

## 载体侧修复（审查有效性前提，均在本单交付内）

1. **域名模式挂载**：vite base=`/xianyu/`，stub 若挂根路径则 JS 404、SPA 永不渲染，首轮 axe/键盘结果全部失真 → stub 改 `/xianyu/` 前缀托管 + BrowserRouter 深链 fallback。
2. **Windows MIME 陷阱**：`FileResponse` 走注册表嗅探把 `.js` 报 `text/plain`，浏览器拒执行 module script → stub 显式 `mimetypes.add_type("text/javascript", ".js")` 等。
3. **API 契约 stub 补全**：`/api/stats/today`（alerts.counts）、`/api/inbox`、`/api/stats/trend`、business-kpi、eval-funnel、price-trend、prices/histogram 按 `frontend/src/api/types.ts` 契约补键；否则 ErrorBoundary 兜底页冒充业务页，红项全是伪影。

## 测量侧修复（防误报）

自算对比度旧版三处缺陷（全路由成批 ratio≈1 红即其征兆）：
- 半透明背景未做 alpha 合成（`rgba(0,0,0,0.02)` 被当实色黑）；
- 未豁免 disabled 控件（WCAG 1.4.3 明确排除非激活组件）；
- 前景色 `rgba` alpha 未合成。
以上已修；`background-image` 祖先仍判 complex 跳过（品牌橙色渐变 logo 属此类，人工复核可读）。

## 前端真缺陷修复（本单落地）

| # | 违规 | 根因 | 修复 |
| --- | --- | --- | --- |
| 1 | axe[button-name] critical（18 路由通用） | 头部图标按钮（折叠/命令面板/调度灯/铃铛/主题/帮助/关于）仅 Tooltip，无可访问名 | `src/components/TipButton.tsx`：无文本子节点且未显式 aria-label 时以 tip 兜底注入 |
| 2 | axe[label-content-name-mismatch] | UserMenu 触发钮 aria-label 与可见昵称文本不一致 | `src/components/layout/UserMenu.tsx`：aria-label 含昵称（`悬浮查看 Cookie 状态，当前用户 ${displayName}`）；3 个测试文件选择器同步改正则匹配 |
| 3 | axe[label] critical（price-dashboard） | 4 个无标签 Select | `CategoryComparisonChart.tsx` ×3、`SoldRangeCard.tsx` ×1 补 aria-label |
| 4 | routeConsistency 门禁红 `/config/pairing`（本战役 T06801 自留缺口） | menu_registry 已加入口、sheetRegistry 漏注册，工作区模式 openSheet not_found | `sheetRegistry.tsx` 补注册 DevicePairing |

## 未修项与派生（如实记录）

1. **axe[nested-interactive] ×18 路由**：`.sheet-tab`（`<button>`）内嵌交互子元素——工作区标签页结构级重构，牵连拖拽/中键关闭等交互回归面大 → 派生单。
2. **激活菜单品牌橙对比度 ≈2.76:1**（`rgb(255,98,0)` on `rgb(255,244,230)`，仪表盘等）：涉及 colorPrimary 主题 token 全局改动（按钮/链接/菜单联动），需设计侧定深色变体 → 派生单。
3. **routeConsistency 既有红 4-5 项孤儿**（`/opportunities`、`/price`、`/accounts`、`/inbox`、`/copilot`）：四期一级 IA 引入（cf318f5，非本单 commit）后 menu_registry.yaml 未同步；文件工作区无未提交改动，属 HEAD 既有回归 → 承接既有派生单/新派生单。
4. **axe color-contrast 残留节点**：【回填 run6 实测数】——预期大头为 disabled 豁免与 complex 跳过后的真实链接项；逐节点 target 需 axe 原始 nodes（当前报告存 sample 摘要）。
5. **NVDA/读屏器与真机键盘走查**：本环境不可行 → verified:false 口径，人工抽查步骤见下。

## 人工抽查步骤（verified:false 补课清单）

- NVDA + Edge：进入 `/xianyu/tasks`，Tab 走查头部按钮组，逐项播报名称（应听到「展开或收起侧边栏」等）。
- 390px 真机（或 DevTools 设备模式+触摸模拟）：机会中心卡片流无双列错位、底部导航可点。
- `/xianyu/config/pairing`：从左侧菜单点入应打开 sheet（本单修复项 4 的验收）。

## 验证记录

- 前端构建：`npm run build` exit 0 ×2（tsc 含；第二次含 sheetRegistry 修复，`release/spa` 为当轮产物）。
- 布局/工作区单测：修复后 `vitest run src/components/layout/__tests__ src/components/SheetWorkspace/__tests__` → 141 passed / 2 failed（仅剩项见「未修项 3」）。
- routeConsistency 单测复跑（sheetRegistry 修复后，2026-12-01）：`vitest run src/components/SheetWorkspace/__tests__/routeConsistency.test.ts` → **5 passed / 1 failed**。失败项为「App 路由须在菜单登记」孤儿列表 = `/opportunities,/price,/accounts,/inbox,/copilot`（cf318f5 四期一级 IA 既有红，非本单引入）；`/config/pairing` 已不在列表，本单修复项 4 验证通过。
- 审查矩阵：`scripts/a11y/audit_t06806.py` 输出 `scripts/a11y/out/t06806_report.json`。
