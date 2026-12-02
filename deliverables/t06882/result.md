## 根因

FR-31 后端已提供 `GET /api/replay/{trace_id}/bundle/preview`（文件清单/大小/SHA256、聊天正文剔除统计），但前端 `ReplayDrawer` 的「导出脱敏诊断包」按钮直接调用 `/bundle`：

- 用户看不到导出包内容与脱敏统计，无法在下载前确认；
- 服务端 409（摘要校验失败）只在前端已有 `intact=false` 时禁用按钮，缺少导出前实时校验与中文提示；
- 导出动作不可撤销，缺少“预览 → 确认 → 下载”的交互闭环。

## 影响范围

- 回放抽屉：`frontend/src/components/ReplayDrawer.tsx`（订单页/行动中心/事件时间线共用的回放入口）。
- 回放 API 客户端：`frontend/src/api/replay.ts`。
- 不改后端；不改变 `/bundle` 下载协议。
- 不涉及演练面板 `RehearsalPanel` 的 `/api/rehearsal/{report_id}/bundle`（不同端点，无 preview 契约）。

## 修复（绝对路径与改动点）

1. `D:\code\otherProjects\XianyuHunter\frontend\src\api\replay.ts`
   - 新增 `ReplayBundleFile`、`ReplayBundlePreview` 类型，对齐后端 `files[]` 与 `privacy` 结构。
   - 新增 `previewBundle(traceId)`：`GET /api/replay/{traceId}/bundle/preview`，trace_id 做 `encodeURIComponent`。
   - 保留 `downloadBundle` 原实现，仅在预览确认后调用。
2. `D:\code\otherProjects\XianyuHunter\frontend\src\components\ReplayDrawer.tsx`
   - 「导出脱敏诊断包」改为先打开预览弹窗，调用 `previewBundle`；不再点击即下载。
   - 弹窗展示：剔除聊天正文条数、聊天正文/凭据/地址是否导出、值级 PII 脱敏状态、文件数、文件名/大小/SHA256 前 16 位（可复制完整值）、脱敏说明。
   - 用户点「确认导出」后才调用 `downloadBundle`；下载开始后提示成功。
   - `previewBundle` 返回 409 时展示「回放摘要校验失败，内容疑似被篡改，禁止导出」，弹窗 footer 只保留「关闭」，不提供确认按钮；404 给出「该链路暂无已落库回放，无法导出」。
   - 预览返回 `intact=false` 时同样禁止导出；下载失败保留弹窗并展示失败原因。
3. `D:\code\otherProjects\XianyuHunter\frontend\src\api\__tests__\replay.test.ts`（新建）
   - 覆盖 trace_id 路径编码、preview 响应中的剔除计数与文件清单。
4. `D:\code\otherProjects\XianyuHunter\frontend\src\components\__tests__\ReplayDrawer.test.tsx`（新建）
   - 覆盖“展示脱敏统计与文件清单，确认后才下载”；
   - 覆盖 409 时中文提示且不出现「确认导出」、不调用下载。

## 验证（实测证据）

- TypeScript：`node ...\typescript\bin\tsc -b frontend\tsconfig.json --pretty false` → `TSC_EXIT=0`。
- ESLint：`eslint src/components/ReplayDrawer.tsx src/api/replay.ts src/api/__tests__/replay.test.ts src/components/__tests__/ReplayDrawer.test.tsx --max-warnings=0` → `ESLINT_EXIT=0`。
- Vitest：2 files passed，3 tests passed，`VITEST_EXIT=0`，耗时 735.20s（collect 636.20s，测试本体 6.71s）。
- jsdom 的 `getComputedStyle() with pseudo-elements` 提示为环境限制，不影响断言。
- 未做真实浏览器 UI 实测；本任务保持 `verified=false`。

## 本次回写

- 实施提交：`159419ff46c8d2e0bcdd214d76f2e61f20f3c145`
- 结果文档：`D:\code\otherProjects\XianyuHunter\deliverables\t06882\result.md`（独立文档提交）

## 已知边界

- 只在 `ReplayDrawer` 接入预览；若后续有其他“诊断包”入口（如演练面板），需按各自后端预览契约单独接入。
- 预览不返回文件正文，前端无法在本地复核 SHA256 与内容，只展示服务端清单。
- 409 的中文提示依赖 `response.status`；若网关改写状态码，只能回落到通用错误文案。
- 不持久化预览数据；关闭弹窗即清空。
