# T06778 行动中心统一收件箱数据流（FR-22）处理结果

## 根因

价格、账号、执行、审批、系统周报五类事实原本分散在 `notifications`、`orders`、`opportunity_actions` 和统计查询中，前端 `/inbox` 仍指向旧通知中心，只能看到 `notifications` 一类来源，无法做到「按优先级分组、每条有来源/时间/深链、已读跨来源同步、按类型筛选」。

本期不改造各生产者的写入事务，而是新增统一收件箱读模型：读取时先把五类来源投影成统一卡片写入 `action_inbox`，再基于该表返回分组与已读状态；来源更新不重置已读，旧通知中心的已读也会在下次同步时带回。

## 影响范围

- 后端新增 `action_inbox` 表与 `/api/v3/inbox` 路由，不改动 `notifications` / `orders` / `opportunity_actions` 的既有写入口径。
- 前端 `/inbox` 由旧通知中心切换为新的行动中心页面；旧 `/notifications` 路由保持可达。
- `/opportunities?focus=<item_id>` 新增一次性深链打开详情能力。
- 不包含动作卡执行、审批回执与审计；这些留给 T06779（FR-23）。

## 修复（文件绝对路径与改动点）

- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\infra\db_models.py`
  - 新增 `ActionInboxRow` 及 `action_inbox` 表：`(user_id,item_key)` 唯一，覆盖 user+created、user+type、user+read_at 索引；`id` 由 `(user_id,item_key)` 稳定派生。
- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\action_inbox.py`
  - 五类来源投影：`price/account` 来自 notifications；`execution` 来自最近 7 天订单与 order/task 通知；`approval` 来自最近一次 `approve+applied` 且无真实订单承接的机会；`weekly` 按 ISO 周聚合本机决策/完成/待支付。
  - `ActionInboxService` 提供同步、列表（type/read/priority 筛选、优先级分组、counts、summary）、`read_one`、批量已读、全部已读；`read_all` 同时清理旧通知中心未读。
  - 深链：价格 → `/items?focus=<item_id>`，账号 → `/accounts`，订单 → `/orders?ref=<order_id>`，审批 → `/opportunities?focus=<item_id>`，周报 → `/timeline`。
- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_inbox.py`
  - 新增 `GET /api/v3/inbox`、`POST /api/v3/inbox/read`、`POST /api/v3/inbox/read_all`、`POST /api/v3/inbox/{item_id}/read`；非法 type/read/priority 返回 400，单条不存在返回 404。
- `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\app.py`
  - 注册 `api_inbox.router`。
- `D:\code\otherProjects\XianyuHunter\frontend\src\api\inbox.ts`、`frontend\src\api\index.ts`
  - 新增 `inboxApi` 与收件箱类型导出。
- `D:\code\otherProjects\XianyuHunter\frontend\src\pages\Inbox\index.tsx`、`inbox.css`
  - 新增行动中心页面：摘要卡、类型 chip、已读/优先级筛选、按优先级分组列表；卡片展示来源、绝对时间、相对时间、未读点与「查看 →」深链；点击未读卡先本地标记已读并调用单条已读接口。
- `D:\code\otherProjects\XianyuHunter\frontend\src\App.tsx`
  - `/inbox` 切换到新页面，旧 `/notifications` 不变。
- `D:\code\otherProjects\XianyuHunter\frontend\src\pages\Opportunities\OpportunitiesPage.tsx`
  - 解析 `focus` 查询参数并在首次进入时打开对应机会详情抽屉。
- `D:\code\otherProjects\XianyuHunter\tests\test_action_inbox.py`
  - 5 个服务层测试：五源投影与元数据、优先级分组与类型筛选、已读回写且不重置、全部已读清空两套表面、用户隔离。
- `D:\code\otherProjects\XianyuHunter\tests\test_action_inbox_api.py`
  - 1 个 API 合同测试：五源返回、类型筛选、非法筛选 400、单条/批量/全部已读。

## 验证（实测证据）

- 后端服务层：`tests/test_action_inbox.py` → **5 passed**，63.45s
  - 证据：`deliverables/t06778/t06778-pytest-service.log`
- 后端 API 合同：`tests/test_action_inbox_api.py` → **1 passed**，60.72s
  - 证据：`deliverables/t06778/t06778-pytest-api.log`
- 前端 TypeScript：`tsc -b` → **exit 0**
  - 证据：`deliverables/t06778/t06778-tsc.log`（成功无输出）
- 前端 ESLint（T06778 涉及文件）→ **exit 0**
  - 证据：`deliverables/t06778/t06778-eslint.log`（成功无输出）
- 验证缺口：页面单测 `frontend/src/pages/Inbox/__tests__/inboxPage.test.tsx` 未取得最终通过结果；`vite build` 在本机停在 `transforming...` 超过 20 分钟未完成。原因是当前 Windows 环境对 `node_modules`/`.venv` 的逐文件 stat 极慢（Python `import sqlalchemy.dialects.sqlite.aiosqlite` 已实测卡在 `_path_stat`），并非 T06778 代码报错。`vitest`/`vite` 进程已停止，未产生可用构建产物。

## 本次回写

- MTask：T06778 已置 running 并新建执行会话；commit `0cd2f1972991524d7332083bad89909fcdff78ab` 已关联（`linked=0 skipped=1`，幂等命中）。
- 未推送远端：`main` 本地领先 origin 一个提交（T06777、T06778）。
