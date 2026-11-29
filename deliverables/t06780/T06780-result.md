## 根因

FR-24 要求免打扰期间的通知不只被计数，而要按小时/天合并成可回看的摘要，且紧急事件能穿透、同一事件不重复、摘要带可操作入口、穿透规则可配置。改造前 `NotifierHub` 在静默时只返回 `quiet_suppressed` 占位结果，被抑制的 `Event` 直接丢弃，没有持久化、没有摘要、也没有穿透规则；前端只能配置开始/结束时间，无法配置摘要粒度或穿透级别。

## 影响范围

- 后端：新增摘要条目表和仓储；新增 `NotificationDigestService`；重构 `NotifierHub` 的静默分支；扩展免打扰配置模型与 API；摘要作为 `notifications(category=system)` 落库，经既有 `ActionInboxService` 自动映射为行动中心 `weekly/digest` 卡片。
- 前端：通知渠道页新增“免打扰期间生成摘要”、汇总粒度、每日摘要时间、important 穿透、额外穿透事件配置。
- 兼容性：`QuietHoursConfig` 新字段均有默认值，旧 YAML 可直接加载；`critical_only=False` 保留旧“全部放行”语义；原 `GET/PUT /api/notifier/quiet-hours` 路径和字段不变，仅新增可选字段。
- 不做：不新建调度线程/定时器，不改变推送渠道 fan-out 逻辑，不把原始 payload 暴露给前端。

## 实现

- `backend/xianyu_hunter/infra/db_models.py`
  - 新增 `NotificationDigestItemRow` / 表 `notification_digest_items`：`user_id/event_key/bucket_key/event_type/severity/task_id/item_id/title/body/deep_link/payload_json/count/status/digest_key/first_seen_at/last_seen_at`。
  - 唯一约束 `(user_id,event_key,bucket_key)`；索引 `(user_id,bucket_key,status)`、`(user_id,status,last_seen_at)`。
- `backend/xianyu_hunter/infra/repo_digest.py`
  - 新增 `upsert_digest_item`：同一用户+事件+窗口只占一行，重复到达累加 `count`，`status=included` 后不会被复活。
  - 新增 `list_digest_items`、`list_pending_digest_buckets`、`mark_digest_items_included`、`latest_digest_items`；全部走 `Connection.execute(...).mappings()`，避免 Core Connection 下 ORM select 返回列标量。
- `backend/xianyu_hunter/infra/repository.py`、`repository_base.py`
  - 两个 Repository 入口都混入 `NotificationDigestMixin`，兼容直接实例化和 `get_repository()`。
- `backend/xianyu_hunter/infra/repo_notifications.py`
  - 新增 `get_notification_by_dedup(dedup_key,user_id)`，用于摘要去重。
- `backend/xianyu_hunter/infra/yaml_config.py`
  - `QuietHoursConfig` 新增 `digest_enabled/digest_interval/digest_time/bypass_severities/bypass_events`；`start/end/digest_time` 统一 HH:MM 校验。
- `backend/xianyu_hunter/domain/events.py`
  - `Event.user_id` 默认为空，Hub 兜底 `default`，让后台线程事件也能按用户隔离摘要。
- `backend/xianyu_hunter/modules/notifier/quiet_hours.py`
  - 新增 `should_bypass(cfg,severity,event_type)`：`critical_only=False` 全放行；否则按 `bypass_severities` / `bypass_events` 放行。
- `backend/xianyu_hunter/modules/notifier/hub.py`
  - `send()` 先收口 `flush_due()` 返回的旧摘要；静默时命中穿透规则直发，否则 `record_suppressed(event)` 入摘要队列并返回 `quiet_suppressed`。
  - 抽出 `_dispatch()` 承担 fan-out 和 events 表落库；新增 `send_immediately()` 供绕过免打扰直发。
  - 新增 `set_digest_service()`/`_digest` 注入。
- `backend/xianyu_hunter/web/services/notification_digest.py`
  - `bucket_key_for`：UTC `hour:YYYY-MM-DDTHH` / `day:YYYY-MM-DD`。
  - `_event_key`：事件类型 + task_id + item_id + 稳定 payload 的 SHA1；排除时间戳、request_id、trace_id、标题/正文等易变字段，同一事件重试不会重复。
  - `record_suppressed`：写摘要条目，同窗口同事件只累加 `count`。
  - `pending`：返回 `enabled/interval/pending_count/item_count/buckets/items`，不下发 `payload_json`。
  - `flush_due`：免打扰中直接返回 `[]`；小时模式取已结束小时，天模式必须过 `digest_time` 且不取当天；多个到期窗口合并成一条摘要。
  - 摘要通知：`level=info`、`category=system`、`link=/inbox?priority=digest`、`dedup_key=digest:{interval}:{bucket}`（多窗口为 `digest:{interval}:{first}~{last}`）；正文每项 `• [标题 ×N](deep_link)`，末尾给出完整摘要入口；生成后 `mark_digest_items_included`。
  - 已有相同 `dedup_key` 摘要时只把新条目归入旧摘要，不重复推送。
- `backend/xianyu_hunter/modules/notifier/templates.py`
  - 新增 `NOTIFY_SENT + payload.digest` 模板分支，渲染摘要标题、正文和行动中心链接。
- `backend/xianyu_hunter/web/routes/api_notifier.py`
  - `QuietHoursBody` 增加摘要/穿透字段和 HH:MM 校验。
  - 新增 `GET /api/notifier/digest`（待发预览 + 最近 5 条已归入条目）和 `POST /api/notifier/digest/flush`（手动收口）；均按 `owner_user_id(request)` 隔离。
- `backend/xianyu_hunter/web/routes/api_inbox.py`
  - 行动中心查询前调用 `flush_due(user_id)`，失败不阻断收件箱。
- `backend/xianyu_hunter/container.py`
  - 新增 `digest_service`；`wire_notifier()` 构造 `NotificationDigestService(repository, config_provider=lambda: hub.quiet_hours_config)` 并注入 Hub，保证免打扰配置 PUT 热更新后摘要服务读到新配置。
- `frontend/src/api/types.ts`
  - `quiet_hours` 增加可选 `digest_enabled/digest_interval/digest_time/bypass_severities/bypass_events`。
- `frontend/src/pages/Config/NotifierChannels/index.tsx`
  - 免打扰卡片新增摘要开关、每小时/每天粒度、每日摘要时间、important 穿透复选框、额外穿透事件 tags 选择；原“仅 critical”文案改为按穿透规则描述。
- `tests/test_notification_digest.py`、`tests/test_notification_digest_api.py`
  - 覆盖去重计数、摘要生成、每日时间闸门、穿透规则、深链、Hub 静默入摘要、摘要 API 合同、摘要进入行动中心。

## 验证

- 服务层 + API：`pytest -q -p no:cov -o addopts= tests/test_notification_digest.py tests/test_notification_digest_api.py` → **7 passed**（129.55s，日志 `deliverables/t06780/t06780-pytest-digest.log`）。
  - 覆盖：同一事件同窗口只累加 count；摘要后 pending 清零；每日 digest_time 未到不提前发；critical/important/按事件名穿透；摘要正文含两个商品深链；Hub 静默事件入摘要且 critical 不入摘要；`GET /api/notifier/digest` 不下发 payload_json；摘要通知进入 `/api/v3/inbox`，`priority=digest`、`type=weekly`、`view` 动作可用。
- 独立探针：`t06780-probe.py` 输出 `record1 True / record2 True / pending 2 1 / quiet flush [] / after quiet 1 通知摘要 · 每小时 · 2 条 / notes [('通知摘要 · 每小时 · 2 条', '/inbox?priority=digest')] / pending after 0`（日志 `t06780-probe.log`）。
- Python 语法：`py_compile` 通过本次 14 个后端文件和 2 个测试文件（日志 `t06780-py-compile.log`）。
- 前端类型/风格：`tsc -b` 与 `eslint src/pages/Config/NotifierChannels/index.tsx src/api/types.ts` 均无错误输出（日志 `t06780-tsc.log`、`t06780-eslint.log`）。
- 页面单测：尝试运行既有 `configPagesSmoke.test.tsx` 的通知渠道用例，但本机 Vitest 启动子进程 `ETIMEDOUT`，未产出断言结果，记录为验证缺口 `t06780-vitest.log`，未据此宣称通过；本次未新增前端页面测试文件。
- 未做真实浏览器 UI 实测；按 MTask 规则保持 `verified=false`。人工复验建议：打开 `/config/notifier` 改摘要粒度为“每天”并保存 → 确认 `quiet_hours.digest_interval=day` 落盘；构造静默事件后打开 `/inbox` → 查看摘要卡、深链和 `priority=digest` 筛选；调用 `GET /api/notifier/digest` 确认 pending 计数。

## 已知限制

- 未新增定时器。摘要收口发生在下一次 `NotifierHub.send()`、打开行动中心或显式 `POST /api/notifier/digest/flush` 时；这是沿用项目“零侵入”原则的取舍。若产品要求到点主动外发摘要，需要另起调度任务，未在本单扩大范围。
- 夜间多个小时窗口会合并为一条“合并 N 个时段”的摘要，避免 8 条夜间摘要轰炸；与“每小时一条”的严格字面解释存在差异，已按“同一事件不重复推送 + 可读性”取舍。
- `critical_only=False` 时所有事件都放行，摘要不会生成；这是旧配置兼容语义，前端未额外解释。

## 本次回写

- 独立提交：`23fbc1008c06539c6f0433cef3f0c11a5d5eb9ae`（19 files changed，1222 insertions，20 deletions）。
- `mtask_link_git_commit {taskNo:T06780, commits:["23fbc10..."]}` 返回 `linked=1 skipped=0 resolved=1`。
- 已建立 T06780 执行会话并 `progress start`；本文件回传后执行 `progress done` 与 `done`（不传 verified，保持 false）。
