# XianyuHunter 故障演练与值守 Runbook（T06903）

> 适用版本：四期（0.4.x）。目标不是替代代码，而是在真实故障发生时让值守人 5 分钟内判断「是否影响交易、先做什么、如何留证」。
>
> 证据优先：任何处置先保留 `/healthz`、`/api/logs/stream`、任务 `execution_state`、订单时间线与诊断包；禁止先删库/重启掩盖现场。

## 1. 入口与观测面

| 面 | 地址/位置 | 用途 | 正常口径 |
| --- | --- | --- | --- |
| 进程健康 | `GET /healthz` | 进程是否存活、启动自检 | `status=ok` |
| 任务列表/详情 | UI `/tasks`、`/tasks/:id`；`GET /api/tasks` | `status`、`execution_state`、最近错误 | 运行中任务有 heartbeat，六阶段不长期停在 `running` |
| 订单 | UI `/orders`；`GET /api/orders` | 真实订单状态与幂等键 | `pending_pay/takeover_pending/succeeded` 与审计一致 |
| 日志 | UI `/logs`、`/logs/errors`；`GET /api/logs/stream` | 结构化日志；凭据字段已脱敏 | 不含 token/cookie/password 明文 |
| 隧道/远程门控 | UI `/maintenance/tunnel`；`GET /api/tunnel/status` | 远程访问是否开启 | 关闭时公网代理请求 403（`REMOTE_ACCESS_DISABLED`） |
| 机会队列 | UI `/opportunities`；`GET /api/opportunities` | 投影状态、计数、排序因子 | `total = counts` 之和；`limit` 不改变 `total` |
| 评估明细 | UI `/evaluations` | 评分维度、视觉降级原因 | 主链路不因 `visual_degraded` 中断 |
| 诊断/维护 | UI `/maintenance`、`/maintenance/db` | 诊断包导出、DB 摘要与完整性 | 导出前预览可见文件清单，默认不含 Cookie 明文 |

## 2. 通用处置顺序

1. **判定影响面**：只影响采集/评估 → 不停止下单；涉及真实订单/支付 → 立即暂停任务与自动执行。
2. **留证**：保存时间窗、任务 ID、订单 ID、`request_id`、诊断包（先预览再导出）。
3. **止血**：暂停相关任务（`status=paused`）或关闭自动执行；不要删除任务/订单。
4. **定位**：按第 3 节场景表查观测点；一次只改一个变量。
5. **恢复**：小流量重跑一轮；确认 `execution_state` 六阶段正常收口、订单幂等未重复。
6. **复盘**：把根因、时间线、改进项写入事故记录；需要代码修复的，开独立待办并附证据。

## 3. 场景处置卡

### 3.1 任务卡在「运行中」/六阶段不动

- **症状**：任务 `status=running`，`execution_state.status=running`，`heartbeat_at` 超过 10 分钟未更新；或进程重启后仍显示旧 run。
- **先查**：`execution_state.lease_id/lease_owner/lease_expires_at`；`logs` 中同 `task_id` 的最后阶段；调度器 `is_running`。
- **处置**：租约过期（`lease_expires_at < now`）时，重启任务由新执行者接管；旧执行者的迟到写入会被拒绝（T06888）。不要手工改 DB 的 `execution_state`。
- **验收**：新 run 的 `lease_id` 变化，六阶段在合理时间内从 `collect` 推进；旧 run 不再覆盖。

### 3.2 机会队列变慢/数量对不上

- **症状**：首屏 > 3s；`total` 与筛选结果不一致；分页重复/漏项。
- **先查**：`GET /api/opportunities?limit=1` 的 `total/counts`；`sort_factors`；DB 中 `items`/`evaluations` 行数。
- **处置**：T06886 后筛选/排序/分页在 SQL 层完成，`limit` 不再截断 `total`。若仍慢，查 `items(user_id)`、`evaluations(item_id,user_id,created_at)` 索引与 `latest` CTE 的执行计划；禁止把 `limit` 调到 1000 当性能补丁。
- **验收**：同一筛选下 `total` 稳定；`offset` 翻页无重复；P95 恢复到基线。

### 3.3 采集全部失败 / Cookie 过期

- **症状**：连续 `collect` 失败，日志出现 `login cookies expired/stale/incomplete`。
- **处置**：按登录态健康页重新登录/导入 Cookie；确认 `unb`、`_m_h5_tk` 等身份 Cookie 完整；不要用旧 Cookie 反复重试触发风控。
- **验收**：单任务小流量采集成功 1 页；Cookie 健康检查通过；再恢复 cron。

### 3.4 真实订单异常/疑似重复下单

- **症状**：同一 `item_id` 出现两条真实订单；订单状态与审计不一致；支付确认页未出现硬中止。
- **立即**：暂停所有自动执行任务；保留订单 ID、`request_id`、批次审计；人工核对支付平台。
- **处置**：以订单幂等键与 `opportunity_actions` 为准，禁止删除订单掩盖；重复单按平台流程退款/关闭，代码侧开缺陷单补唯一约束。
- **验收**：订单表同 `(user_id,item_id,type=real)` 无重复活跃单；审计可回放到每一次批准。

### 3.5 Outbox/通知积压（7×24 场景）

- **症状**：通知延迟持续增大；`outbox` pending 行数单调上升；重启后重复发送。
- **先查**：pending 最老 `created_at`、重试次数、最后错误；通知渠道限流/网络。
- **处置**：先停新增自动执行，保留 Outbox；按渠道降速重试；确认消费端按 `event_id` 幂等。禁止清空 Outbox 表。
- **验收**：积压不再增长并在窗口内清空；同一事件只产生一条外部消息。

### 3.6 SQLite 锁/磁盘满

- **症状**：`database is locked`、写入超时；磁盘使用率 > 90%。
- **处置**：停止批处理/维护任务；检查 WAL 大小与长事务；清理可再生的缓存/日志（保留诊断包）；不要直接删 `*.db-wal`。
- **验收**：`PRAGMA integrity_check` 通过；写入恢复；WAL 回落到正常水位。

### 3.7 远程访问暴露/暴力尝试

- **症状**：公网 401/403 激增；日志出现扫描路径；`REMOTE_ACCESS_DISABLED` 或 `REMOTE_RATE_LIMITED`。
- **处置**：关闭隧道或 `REMOTE_ACCESS_ENABLED=False`；轮换 `WEB_TOKEN`；检查代理头来源；保留脱敏日志。
- **验收**：公网请求被 403；本地直连正常；日志无凭据明文（T06892）。

### 3.8 视觉辅助降级（FR-34）

- **症状**：评估明细出现 `visual_degraded`；`visual_similarity` 缺失。
- **处置**：这是设计内降级，主链路继续按关键词/价格评估；检查模型文件/超时配置，不要因视觉不可用暂停任务。
- **验收**：明细展示「视觉辅助，非真伪鉴定」与降级原因；任务仍产出评估结果。

## 4. 演练记录模板

```
演练编号：
场景：
开始/结束（UTC+8）：
触发方式（真实/注入）：
影响面（采集/评估/订单/通知）：
观测证据（healthz/log/request_id/诊断包路径）：
处置动作与时间线：
是否产生真实订单：是/否
恢复验收：
根因与改进项（待办编号）：
```

## 5. 禁止事项

- 禁止 sqlite 直写任务/订单/机会状态；禁止删除证据表。
- 禁止在未暂停自动执行的情况下重放真实订单。
- 禁止把 Cookie/token/密码贴进工单、聊天或截图；日志与诊断包按脱敏口径使用。
- 禁止用「重启一切」替代根因定位；重启前先留证。
