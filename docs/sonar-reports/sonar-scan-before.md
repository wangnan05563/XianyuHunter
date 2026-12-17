# SonarQube 扫描报告（修复前基线）

- 扫描日期：2026-12-17（Asia/Shanghai）
- 项目：`XianyuHunter`（Sonar projectKey：`xianyu_hunter`）
- 扫描基线：`main` @ `185f491`
- 引擎：SonarQube Community Build 26.1.0.118079 + SonarScanner CLI 8.0.1.6346
- 说明：任务书提供的访问凭证经 REST 实测返回 HTTP 401，不可用；扫描改用本机隔离实例 `http://127.0.0.1:19020` 的管理员 Token，项目范围、规则与质量门禁口径不变。

## 1. 总体结论

基线共发现 **210 个问题**：BLOCKER 1、CRITICAL 56、MAJOR 85、MINOR 68、INFO 0；其中 BUG 4、CODE_SMELL 206、VULNERABILITY 0。另有 62 个安全热点待人工复核。质量门禁（默认 Sonar way）当时为 OK、无条件项。

| 指标 | 基线值 |
|---|---:|
| ncloc | 124841 |
| complexity | 24778 |
| cognitive_complexity | 18149 |
| violations | 210 |
| bugs | 4 |
| code_smells | 206 |
| vulnerabilities | 0 |
| security_hotspots | 62 |
| coverage | 41.6 |
| duplicated_lines_density | 0.8 |
| sqale_index | 1432 |
| reliability_rating | 3.0 |
| security_rating | 1.0 |
| sqale_rating | 1.0 |
| comment_lines_density | 18.9 |

## 2. 问题分布

### 按严重程度

| 等级 | 数量 |
|---|---:|
| BLOCKER | 1 |
| CRITICAL | 56 |
| MAJOR | 85 |
| MINOR | 68 |

### 按类型与模块

| 类型 | 数量 |
|---|---:|
| BUG | 4 |
| CODE_SMELL | 206 |

按区域：backend **92**，frontend **118**。

### 高频规则 Top 15

| 规则 | 数量 | 含义（示例） |
|---|---:|---|
| python:S3776 | 38 | 认知复杂度超限 |
| typescript:S3358 | 29 | 嵌套三元表达式 |
| python:S3358 | 14 | 嵌套三元表达式 |
| typescript:S7764 | 12 | 优先使用 globalThis（禁止直接使用 window） |
| typescript:S6571 | 11 | 联合类型成员被更宽类型覆盖 |
| typescript:S6759 | 9 | 仅读属性应标记 readonly（React props） |
| python:S7519 | 9 | 字典推导可改为 dict.fromkeys |
| python:S1172 | 8 | 未使用函数参数 |
| python:S1192 | 8 | 重复字符串字面量 |
| typescript:S6819 | 8 | 使用语义化 HTML 而非 ARIA role |
| python:S125 | 6 | 注释掉的代码 |
| typescript:S7735 | 6 | 意外取反条件 |
| typescript:S4325 | 5 | 多余类型断言 |
| typescript:S4624 | 4 | 嵌套模板字符串 |
| typescript:S2004 | 4 | 函数嵌套过深 |

### 问题最多的文件 Top 15

| 文件 | 数量 |
|---|---:|
| backend/xianyu_hunter/web/routes/api_opportunities.py | 16 |
| frontend/src/pages/Opportunities/OpportunitiesPage.tsx | 9 |
| backend/xianyu_hunter/web/services/action_inbox.py | 8 |
| backend/xianyu_hunter/modules/copilot.py | 8 |
| frontend/src/components/CopilotDrawer.tsx | 7 |
| frontend/src/pages/Accounts/DiagnosticsPanel.tsx | 6 |
| frontend/src/pages/Inbox/index.tsx | 6 |
| frontend/src/pages/Opportunities/OpportunityDetailDrawer.tsx | 6 |
| frontend/src/components/SheetWorkspace/SheetTabs.tsx | 6 |
| frontend/src/api/opportunity.ts | 6 |
| backend/xianyu_hunter/modules/market_benchmark.py | 5 |
| frontend/src/api/proposals.ts | 5 |
| frontend/src/components/PriceTrendChart.tsx | 5 |
| frontend/src/pages/Tasks/TaskBatchEditModal.tsx | 5 |
| frontend/src/pages/Tasks/TaskExecutionStepper.tsx | 5 |

## 3. 阻断级（BLOCKER）问题

| 规则 | 文件:行 | 说明 |
|---|---|---|
| typescript:S3516 | frontend/src/pages/Tasks/components/TaskVisualConfig.tsx:79 | Refactor this function to not always return the same value. |

## 4. 严重级（CRITICAL）问题分布

| 规则 | 文件 | 行 | 说明 |
|---|---|---:|---|
| python:S1192 | backend/xianyu_hunter/web/routes/api_opportunities.py | 470 | Define a constant instead of duplicating this literal "已加入观察" 3 times. |
| python:S1192 | backend/xianyu_hunter/web/routes/api_opportunities.py | 801 | Define a constant instead of duplicating this literal "/opportunities" 3 times. |
| python:S1192 | backend/xianyu_hunter/web/routes/api_opportunities.py | 831 | Define a constant instead of duplicating this literal "商品一致性" 5 times. |
| python:S1192 | backend/xianyu_hunter/web/routes/api_opportunities.py | 1439 | Define a constant instead of duplicating this literal "机会不存在或尚未完成评估" 3 times. |
| python:S1192 | backend/xianyu_hunter/web/routes/api_price_intelligence.py | 36 | Define a constant instead of duplicating this literal "任务不存在" 3 times. |
| python:S1192 | backend/xianyu_hunter/web/routes/api_replay.py | 48 | Define a constant instead of duplicating this literal "任务不存在" 3 times. |
| python:S1192 | backend/xianyu_hunter/web/routes/api_replay.py | 111 | Define a constant instead of duplicating this literal "该链路暂无已落库回放" 3 times. |
| python:S1192 | backend/xianyu_hunter/web/services/notification_digest.py | 178 | Define a constant instead of duplicating this literal "/inbox?priority=digest" 4 times. |
| python:S3776 | backend/xianyu_hunter/modules/circuit_console.py | 136 | Refactor this function to reduce its Cognitive Complexity from 17 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/circuit_console.py | 288 | Refactor this function to reduce its Cognitive Complexity from 19 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/collector/_base.py | 250 | Refactor this function to reduce its Cognitive Complexity from 18 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/copilot.py | 465 | Refactor this function to reduce its Cognitive Complexity from 27 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/copilot.py | 539 | Refactor this function to reduce its Cognitive Complexity from 19 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/decision_explain.py | 55 | Refactor this function to reduce its Cognitive Complexity from 27 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/decision_explain.py | 141 | Refactor this function to reduce its Cognitive Complexity from 23 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/diagnostics.py | 192 | Refactor this function to reduce its Cognitive Complexity from 32 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/diagnostics.py | 313 | Refactor this function to reduce its Cognitive Complexity from 26 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/diagnostics.py | 409 | Refactor this function to reduce its Cognitive Complexity from 16 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/guardrails.py | 68 | Refactor this function to reduce its Cognitive Complexity from 20 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/guardrails.py | 100 | Refactor this function to reduce its Cognitive Complexity from 51 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/market_benchmark.py | 123 | Refactor this function to reduce its Cognitive Complexity from 57 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/notifier/hub.py | 334 | Refactor this function to reduce its Cognitive Complexity from 21 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/notifier/outbox.py | 149 | Refactor this function to reduce its Cognitive Complexity from 21 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/notifier/templates.py | 241 | Refactor this function to reduce its Cognitive Complexity from 16 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/price_watch.py | 447 | Refactor this function to reduce its Cognitive Complexity from 17 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/proposal.py | 50 | Refactor this function to reduce its Cognitive Complexity from 23 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/replay.py | 129 | Refactor this function to reduce its Cognitive Complexity from 37 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/replay.py | 252 | Refactor this function to reduce its Cognitive Complexity from 45 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/risk_guard.py | 172 | Refactor this function to reduce its Cognitive Complexity from 21 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/modules/scheduler.py | 418 | Refactor this function to reduce its Cognitive Complexity from 20 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/middleware/auth.py | 133 | Refactor this function to reduce its Cognitive Complexity from 22 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_opportunities.py | 450 | Refactor this function to reduce its Cognitive Complexity from 21 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_opportunities.py | 721 | Refactor this function to reduce its Cognitive Complexity from 17 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_opportunities.py | 920 | Refactor this function to reduce its Cognitive Complexity from 25 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_opportunities.py | 1280 | Refactor this function to reduce its Cognitive Complexity from 16 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_opportunities.py | 1490 | Refactor this function to reduce its Cognitive Complexity from 31 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_opportunities.py | 1587 | Refactor this function to reduce its Cognitive Complexity from 18 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_orders.py | 752 | Refactor this function to reduce its Cognitive Complexity from 30 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_tasks.py | 770 | Refactor this function to reduce its Cognitive Complexity from 17 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/routes/api_tasks.py | 895 | Refactor this function to reduce its Cognitive Complexity from 24 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/services/action_cards.py | 144 | Refactor this function to reduce its Cognitive Complexity from 21 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/services/action_cards.py | 224 | Refactor this function to reduce its Cognitive Complexity from 38 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/services/action_inbox.py | 130 | Refactor this function to reduce its Cognitive Complexity from 18 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/services/action_inbox.py | 265 | Refactor this function to reduce its Cognitive Complexity from 25 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/services/action_inbox.py | 545 | Refactor this function to reduce its Cognitive Complexity from 23 to the 15 allowed. |
| python:S3776 | backend/xianyu_hunter/web/services/notification_digest.py | 297 | Refactor this function to reduce its Cognitive Complexity from 19 to the 15 allowed. |
| python:S5655 | backend/xianyu_hunter/modules/proposal.py | 302 | Change this argument; Function "proposal_to_dict" expects a different type |
| python:S5754 | backend/xianyu_hunter/desktop/tray.py | 73 | Catch a more specific exception or reraise the exception |
| typescript:S2004 | frontend/src/pages/Inbox/index.tsx | 136 | Refactor this code to not nest functions more than 4 levels deep. |
| typescript:S2004 | frontend/src/pages/Inbox/index.tsx | 139 | Refactor this code to not nest functions more than 4 levels deep. |
| typescript:S2004 | frontend/src/pages/Inbox/index.tsx | 455 | Refactor this code to not nest functions more than 4 levels deep. |
| typescript:S2004 | frontend/src/pages/Items/ItemList.tsx | 1301 | Refactor this code to not nest functions more than 4 levels deep. |
| typescript:S3776 | frontend/src/pages/Dashboard/components/BriefingCard.tsx | 20 | Refactor this function to reduce its Cognitive Complexity from 16 to the 15 allowed. |
| typescript:S3776 | frontend/src/pages/Opportunities/OpportunitiesPage.tsx | 140 | Refactor this function to reduce its Cognitive Complexity from 29 to the 15 allowed. |
| typescript:S3776 | frontend/src/pages/Opportunities/OpportunityDetailDrawer.tsx | 73 | Refactor this function to reduce its Cognitive Complexity from 19 to the 15 allowed. |
| typescript:S3776 | frontend/src/pages/Tasks/TaskEditor.tsx | 353 | Refactor this function to reduce its Cognitive Complexity from 17 to the 15 allowed. |

## 5. 原始数据

- `raw/before-issues.json` / `raw/before-issues.txt`：全部问题明细（含规则、文件、行号、消息）
- `raw/before-measures.json`：指标度量
- `raw/before-qualitygate.json`：质量门禁
- `raw/before-hotspots.json`：安全热点
- `scan-before-scanner.log`：扫描器日志


