## 根因

FR-23 在 T06778 完成统一收件箱后仍只有「读通知」：收件箱条目没有动作入口，审批、账号、执行、价格等卡片无法在通知内直接闭环；同时缺少动作执行审计、危险动作二次确认和失败保留通知的约束。前端 `/inbox` 也仍以纯消息卡片展示，动作按钮与结果回执缺失。

## 影响范围

- 后端：`action_inbox` 读模型增加 `actions` 动作矩阵；新增动作执行、审计、幂等与二次确认服务；新增动作卡 API 和审计回放 API；新增 `action_audits` 表。
- 前端：统一收件箱每条卡片新增动作按钮、确认弹窗、失败审计提示、查看动作跳转。
- 兼容性：原 `/notifications` 仍可达；T06778 的收件箱列表/已读/筛选接口保持原字段，仅新增可选 `actions` 字段。
- 未改生产配置、调度器或通知渠道配置；`pause/retry` 只复用已有任务控制接口，不新建任务。

## 修复

- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\action_cards.py`
  - `build_action_cards`：按卡片类型生成动作矩阵。审批卡 `approve/dry_run/view`；执行卡 `retry/pause/dry_run/view`；账号卡 `self_heal/view`；价格/周报仅 `view`。任务不存在或不在运行中时，依赖任务的动作返回 `enabled=false` 与 `disabled_reason`。
  - `ActionCardService.act`：所有非 `view` 动作先返回确认；危险动作（`approve/retry`）额外签发 10 分钟一次性 `confirmation_token`，第二次必须同 `request_id + confirm=true + token`。`view` 无需确认，直接执行。
  - 幂等：`(user_id, request_id)` 唯一；同一成功请求重放直接返回首次回执并标 `idempotent=true`，审计不重复写入。
  - 失败不丢通知：执行失败只写 `action_audits(status=failed)`；`action_inbox` 保持 `open` 且不写 `read_at`。成功才按 `closes_item` 决定关闭或只标已读。
  - 审计：`action_audits` 记录 trace_id、动作、确认等级、payload/result、错误码与起止时间；`GET /api/v3/audit/{trace_id}` 返回脱敏后的 payload/result。
  - 执行复用：`approve/dry_run` 复用机会批量决策；`pause/retry` 复用任务控制；执行卡演练复用 `trigger_dry_run`；账号自愈复用 unified health；`view` 返回卡片深链。
- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\infra\db_models.py`
  - 新增 `ActionAuditRow` / `action_audits`：`(user_id, request_id)` 唯一，trace_id、user+created、item_id 索引。
- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_inbox.py`
  - 新增 `InboxActRequest` 与 `POST /api/v3/inbox/{item_id}/act`；不存在/已关闭 404，其余动作错误 400。
- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_audit.py`
  - 新增 `GET /api/v3/audit/{trace_id}`，仅当前用户可见，404 不泄露。
- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\action_inbox.py`
  - `list()` 为每个条目附加 `actions`，动作矩阵仍由动作卡服务按事实生成，避免收件箱与动作两套判断。
- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\app.py`
  - 注册 `api_audit` 路由。
- `D:\code\otherProjects\XianyuHunter\frontend\src\api\inbox.ts`、`frontend/src/api/index.ts`
  - 新增 `InboxAction/InboxActParams/InboxActResponse/InboxAuditResponse` 与 `inboxApi.act/audit`。
- `D:\code\otherProjects\XianyuHunter\frontend\src\pages\Inbox\index.tsx`、`inbox.css`
  - 每条卡片增加动作按钮；危险动作先 `confirm=false` 预检拿 token，再弹二次确认；`view` 成功后按 `result.deep_link` 跳转；失败展示审计 trace；动作中禁用按钮；确认弹窗区分危险与普通动作。
- `D:\code\otherProjects\XianyuHunter\tests\test_action_cards.py`、`tests\test_action_cards_api.py`
  - 覆盖动作矩阵、令牌缺失/错误、失败保留通知、view 无确认与幂等、审计脱敏、API 合同。

## 验证

- 服务层 + API：`pytest -q -p no:cov -o addopts= tests/test_action_cards.py tests/test_action_cards_api.py` → **6 passed**（184.76s，日志 `deliverables/t06779/t06779-pytest-all.log`）。
  - 实测覆盖：动作矩阵与任务禁用；view 无确认成功且同 request_id 重放 `idempotent=true`；危险动作缺 token/错 token 抛错；无 Cookie 审批返回 `failed` 且卡片仍 `open`/未读；审计 replay 将 token/cookie 脱敏为 `[已脱敏]`；API `actions` 字段、view+audit、approve 二次确认、非法 action 422、不存在 404。
- T06778 收件箱回归：`pytest -q -p no:cov -o addopts= tests/test_action_inbox.py tests/test_action_inbox_api.py` → **6 passed**（254.91s，日志 `deliverables/t06779/t06779-pytest-inbox-regression.log`）。
- Python 语法：`py_compile` 通过 `db_models.py`、`action_cards.py`、`action_inbox.py`、`api_inbox.py`、`api_audit.py`、`app.py`、两份动作卡测试。
- 前端类型/风格：`tsc -b` 与 `eslint src/pages/Inbox/index.tsx src/api/inbox.ts src/pages/Inbox/__tests__/inboxPage.test.tsx` 均无错误输出（日志 `t06779-tsc.log`、`t06779-eslint.log`）。
- 页面单测：已补充「查看动作跳转 + 危险动作预检/二次确认」用例；本机文件 stat 极慢，Vitest 停在 `RUN` 未产出结果，仅记录为验证缺口 `t06779-vitest-inbox.log`，未据此宣称通过。
- 未做真实浏览器 UI 实测，按 MTask 规则保持 `verified=false`；人工复验建议：打开 `/inbox`，对审批卡点批准执行 → 确认弹窗 → 观察成功/失败回执与审计 trace；对价格卡点查看价格 → 跳转商品详情。

## 本次回写

- 独立提交：`cfd9ec7c225e87c8ac1bf862bd3f5d2c92ff8fff`（13 files changed，1632 insertions，44 deletions）。
- `mtask_link_git_commit {taskNo:T06779, commits:["cfd9ec7c..."]}` 返回 `linked=1 skipped=0 resolved=1`。
- 已建立 T06779 执行会话并 `progress start/ping`；本文件回传后执行 `progress done` 与 `done`（不传 verified，保持 false）。
