## 根因

FR-05 要求采集、评估、执行三条链路可分别暂停，且顶栏、账号页、任务页看到同一份状态、恢复需二次确认；T06777 之前只有任务级 `paused`，没有整机安全阀。全局状态没有持久化载体，Worker/Scheduler/Buyer/批量采集各自为政：任务暂停只影响单个任务，换账号或换任务即可绕过；前端也没有统一读取源，无法做到跨页同步。若只在前端加开关，刷新页面即丢失，且直接调 API 仍能启动任务，因此必须建立“服务端单例状态 + 所有执行入口统一校验 + 前端 Provider 广播”的闭环。

## 影响范围

- 后端：新增 `runtime_pauses` 表与 `RiskGuard`；`TaskScheduler` 的 `start/resume/precheck_resume/trigger_dependent_tasks`，`TaskWorker` 的采集/评估入口，`Buyer.buy` 的执行入口，`BatchRefreshScheduler` 的定时批次与逐商品循环，`POST /api/batch-refresh/trigger`、`POST /api/tasks/{id}/control` 的 resume/restart 全部接安全阀。
- 前端：新增 `/api/v3/risk/status`、`/api/v3/risk/pause` 客户端；`GlobalPauseProvider` 15s 轮询并在写成功后回写状态；顶栏 `GlobalPauseBadge`、内容区跨页 `GlobalPauseBanner`、账号与风控页 `GlobalPausePanel` 三开关、原因输入与恢复二次确认。
- 事件：`risk.paused` / `risk.resumed` 审计事件，事件中心显示“全局暂停/全局恢复”。
- 语义边界：执行暂停只阻止新的下单尝试，不修改已提交到平台的订单；采集暂停不把运行中批次粗暴打断，当前商品处理完后在商品间等待恢复。
- 不在范围：真实浏览器视觉走查、移动端布局接入、手动单商品轻量刷新/官方采集端点是否也阻断（见验证缺口）。

## 修复（绝对路径与改动点）

1. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\infra\db_models.py`
   - 新增 `RuntimePauseRow`（表 `runtime_pauses`，`scope` 主键，`paused/reason/updated_by/updated_at`），整机单例、不按用户隔离；`Repository.init_db` 的 `create_all` 自动建表。
2. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\modules\risk_guard.py`
   - 新增 `RiskGuard`：`RISK_SCOPES=("collect","evaluate","execute")`；`is_paused` 1s TTL 缓存 + 锁；`status()` 返回 `scopes/paused_scopes/any_paused/summary/revision/generated_at`；`apply()` 单事务 SQLite upsert、失效缓存、逐阶段写 `risk.paused|risk.resumed` 审计。
   - `_iso` 对 SQLite naive 时间补 UTC，前端本地化不再偏移 8 小时。
3. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_risk.py`
   - 新增 `GET /api/v3/risk/status`、`POST /api/v3/risk/pause`；暂停必须原因；任一恢复且 `confirm=false` 返回 `confirmation_required` 且不写库；`confirm=true` 原子应用；返回状态、变更、审计条数。
4. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\container.py`
   - 新增 `risk_guard` 字段；`build_default_container` 在 repo/bus 后构造并注入 Buyer、Worker、Scheduler；`web/app.py` 注册 `api_risk`。
5. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\modules\scheduler.py`
   - `set_risk_guard` / `assert_global_collect_active`；`start`、`resume`、`precheck_resume`（`reason_code=global_pause`）、`trigger_dependent_tasks` 均阻断；`api_tasks.control_task` 在写 DB 前调用公开校验，resume/restart 不会先改 running 再回滚。
6. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\modules\worker.py`
   - 新增 `risk_guard` 与 `_global_phase_paused`；`run_once` 搜索前查 collect（不发起搜索、不把全局暂停误记为会话失效），搜索后落库/评估前查 evaluate（保留搜索结果但不落半成品），`_attempt_buy` 查 execute。
7. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\modules\buyer.py`
   - 新增 `risk_guard` 与 `_global_execution_pause_result`；`buy` 在锁入口和真正 `_run_buy_attempt` 前各查一次 execute，暂停返回 `BuyResult(FAILED, error=...)`，不写订单。
8. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\modules\batch_refresh_scheduler.py`
   - 定时批次启动前查全局采集；已运行批次在每个商品之间等待恢复；不粗暴中断当前商品写库。
9. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_batch_refresh.py`
   - `POST /api/batch-refresh/trigger` 在全局采集暂停时返回 409，避免手动批量采集绕过。
10. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\domain\events.py` / `frontend\src\constants\eventTypes.ts`
    - 新增 `risk.paused`（important/orange）与 `risk.resumed`（info/green）事件标签。
11. `D:\code\otherProjects\XianyuHunter\frontend\src\api\risk.ts` / `frontend\src\api\index.ts`
    - 新增 `riskApi.getStatus/pause` 与 `RiskScope/RiskStatus/RiskPauseChange/RiskPauseResponse` 等类型并聚合导出。
12. `D:\code\otherProjects\XianyuHunter\frontend\src\contexts\GlobalPauseContext.tsx`
    - `GlobalPauseProvider` 15s 轮询、写后回写状态、无 Provider 时安全 fallback；`describePausedScopes` 统一文案。
13. `D:\code\otherProjects\XianyuHunter\frontend\src\components\layout\MainLayout.tsx`、`GlobalPauseBadge.tsx`、`GlobalPauseBanner.tsx`
    - Provider 包住 `LayoutContent`；顶栏状态灯（`aria-label=全局暂停状态：...`，任一通道暂停显示“已暂停”）；内容区常驻 warning banner，列暂停阶段/原因与“去账号页恢复”。
14. `D:\code\otherProjects\XianyuHunter\frontend\src\pages\AntiCrawl\GlobalPausePanel.tsx`、`frontend\src\pages\AntiCrawl\index.tsx`
    - 账号与风控页三开关、原因 TextArea、应用变更；暂停必须原因；任一恢复弹 `modal.confirm`“确认恢复全局运行？”；显示 `updated_at` 本地时间。
15. 测试：
    - `D:\code\otherProjects\XianyuHunter\tests\test_risk_guard.py` 8 条（持久化/缓存/审计、API 契约、重复 scope、批量采集 409、control resume 写库前阻断、Scheduler、Buyer、Worker）。
    - `D:\code\otherProjects\XianyuHunter\frontend\src\pages\AntiCrawl\__tests__\globalPausePanel.test.tsx`、`frontend\src\components\layout\__tests__\globalPauseBadge.test.tsx`。

## 验证（实测证据）

- 后端定向：`D:\code\otherProjects\XianyuHunter\.venv\Scripts\python.exe -m pytest tests/test_risk_guard.py -q` → `8 passed, 5 warnings in 132.98s`，退出 0；日志 `D:\code\otherProjects\XianyuHunter\deliverables\t06777\t06777-pytest-final.log`。
- 前端定向：`npx vitest run globalPauseBadge.test.tsx globalPausePanel.test.tsx antiCrawlSmoke.test.tsx` → `3 passed (3)`，`Duration 474.42s`；日志 `D:\code\otherProjects\XianyuHunter\deliverables\t06777\t06777-vitest-final.log`。
- TypeScript：`npx tsc -b` → 退出 0；记录 `D:\code\otherProjects\XianyuHunter\deliverables\t06777\t06777-tsc-final.log`。
- ESLint：`npx eslint src` → 退出 0，`0 errors, 41 warnings`，全部为仓库既有 warning，T06777 目标文件无 warning；日志 `D:\code\otherProjects\XianyuHunter\deliverables\t06777\t06777-eslint-final.log`。
- 生产构建：`npm run build` → 退出 0，`4755 modules transformed`，`built in 2m 12s`，PWA `precache 138 entries (4755.83 KiB)`；日志 `D:\code\otherProjects\XianyuHunter\deliverables\t06777\t06777-build-final.log`。
- 真实 HTTP 冒烟：独立 uvicorn `127.0.0.1:18080` 挂载 `api_risk`，7 步全部通过：初始正常 → 无原因暂停 400 → 采集+执行暂停 applied → 状态 `全局已暂停：采集、执行` → 恢复无 confirm 返回 `confirmation_required` 且仍暂停 → confirm 恢复采集 → confirm 恢复执行后 `any_paused=false`；`updated_at` 带 `+00:00`。证据 `D:\code\otherProjects\XianyuHunter\deliverables\t06777\t06777-http-smoke.json`，脚本同目录 `t06777_http_smoke.py`。
- Git：`git diff --cached --check` 通过；提交 `2b07ed2f8e8fcaef5f1874058565292ace476df4`，`24 files changed, 1540 insertions(+), 28 deletions(-)`，未裹挟 3 个遗留 WIP 测试、历史 `perf/`/`deliverables/` 删除项及 `antiCrawlSmoke.test.tsx` 等既有未跟踪文件。
- MTask git 关联：`mtask_link_git_commit` 返回 `linked=1 skipped=0 resolved=1`。

验证缺口（按诚实口径记录，故 `verified:false`）：
- 未启动真实后端 + 浏览器做顶栏灯、跨页 banner、账号页三开关、恢复确认弹窗的视觉与交互走查；1440/1280、暗色、真实数据未人工验收。
- 移动端 `MobileLayout/MobileRoutes` 未接 Provider/Badge/Banner，移动端账号页暂无全局暂停面板；本任务只覆盖桌面端。
- 手动单商品轻量刷新 `POST /api/items/{item_id}/refresh` 与官方采集端点未纳入采集暂停阻断；定时批次、Worker、Scheduler、手动批量采集已覆盖。
- 全局采集暂停不把正在运行的批次立即投影为 paused，只保证当前商品处理完并在下一个商品前等待恢复。
- 未对真实运行中的完整后端做 scheduler `start` 被 400 的浏览器呈现验证，只做了路由层与单测。

## 本次回写

- commit `2b07ed2f8e8fcaef5f1874058565292ace476df4` 已通过 `mtask_link_git_commit` 关联，`linked=1 skipped=0 resolved=1`。
- 本结论文档经 `result T06777` 回传；随后执行 `progress done T06777` 与 `done T06777`（不传 verified，保持 `verified:false`）。
- 未创建派生子任务：T06778「行动中心与动作回执」已在四期任务链中，上述验证缺口为观察提示，不构成新的实施项（仅观察不建单）。
