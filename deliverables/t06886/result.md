# T06886 机会队列全量物化扩展性优化

## 根因

1. `GET /api/opportunities` 的 `_QUEUE_SQL` 没有 SQL `LIMIT/OFFSET`：候选量再大也会把全部机会行物化到 Python，再逐条 `_project`、过滤、计数、排序和切片，`limit=50` 只约束返回页，不约束扫描成本。
2. 基准过程中又定位到第二处瓶颈：`_latest_eval_sql()` 用相关子查询逐商品查找最新评估，5k 候选时退化为 O(n²)。实测同库 `_query_rows` 5000 条约 9.08s，`_queue_scope_counts` 约 11.7s，`_query_queue_page` 约 12.8s；即使保留旧路径，5k 请求也在 9s 量级。
3. 因此仅加 SQL 分页还不够，必须同时把“最新评估”选择改成一次窗口分区排序，才能让 5k/20k 基准真实反映下推收益。

## 影响范围

- 机会队列列表的筛选（`status/task_id/q`）、白名单排序（`score/saving/confidence/price_asc/first_seen`）、分页与状态计数。
- `_latest_eval_sql()` 同时被队列列表、机会详情和队列统计复用，改写后三处共享同一套“同一商品取最新评估”语义。
- 候选总数 ≤1000 时仍走原全量投影路径，逐字段输出不变；只有超过 `_QUEUE_PUSHDOWN_THRESHOLD=1000` 且排序可下推时才启用 SQL 分页。
- 不改前端、响应字段、状态优先级、批量决策与保存视图行为。

## 修复（绝对路径与改动点）

### 提交 `a01a7bb`：SQL 下推分页与计数

`D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_opportunities.py`

- 新增 `_QUEUE_PUSHDOWN_THRESHOLD = 1000`，明确小库/大库边界。
- 新增 `_QUEUE_BASE_CTE`：`stats` 先算 `age_days/saving/confidence/has_active_order`，`base` 再算 `freshness/rank_score/status`；状态优先级与 `_project` 对齐（执行订单 > 已售/超期 > 人工忽略 > 人工观察 > 评分/目标价 > 待决策）。
- 新增 `_QUEUE_COUNTS_SQL` + `_queue_scope_counts`：状态计数直接 `GROUP BY status`，不再先构造全量机会 dict。
- 新增 `_queue_order_clause` 白名单排序与 `_query_queue_page` 的 `LIMIT/OFFSET`。
- `list_opportunities` 改为“先聚合计数 → 超过阈值走 SQL 分页 → 否则保留旧路径”，`total` 始终来自 scope 计数。

### 提交 `536cfa5`：消除最新评估 O(n²)，补基准与契约测试

`D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_opportunities.py`

- `_latest_eval_sql()` 由逐商品相关子查询改为 `ROW_NUMBER() OVER (PARTITION BY item_id ORDER BY created_at DESC, id DESC)`，外层 `_rn = 1`；语义仍是“同一商品按创建时间、id 倒序取最新一条”。

`D:\code\otherProjects\XianyuHunter\tests\test_opportunities_queue.py`

- 保留 `test_queue_large_candidate_set_uses_sql_pushdown`（1002 条全 pending 候选，对比下推/旧路径 `total/items/counts`）。
- 新增 `test_queue_large_mixed_status_sort_and_filters_contract`：1200 条混合候选，覆盖 `pending/observing/needs_review/executed/missed` 五种状态、6 组白名单排序、`status/task_id/q` 过滤；逐项对比下推与旧路径的 `total/counts/前 50 条 id/status`。

`D:\code\otherProjects\XianyuHunter\scripts\perf\queue_page_t06886.py`

- 新增 T06886 专用基准：bulk insert 造 5k/20k 条 low 风险候选，`TestClient` 对比旧全量路径与 SQL 下推路径；每个端点 1 次 warmup + 10 次计时，P95 采用 nearest-rank（10 次样本取最大值），并断言 `total` 与 `top10` 一致。

报告：

- `D:\code\otherProjects\XianyuHunter\scripts\perf\out\queue_t06886_5k.json`
- `D:\code\otherProjects\XianyuHunter\scripts\perf\out\queue_t06886_20k.json`

## 验证（实测证据）

### 回归测试

```text
D:\code\otherProjects\XianyuHunter\.venv\Scripts\python.exe -m pytest tests/test_opportunities_queue.py -q --no-cov
15 passed, 5 warnings in 37.82s
```

旧 14 用例全绿，新增混合状态/排序/过滤契约用例通过；无前端改动，未做浏览器 UI 实测。

### 5k / 20k 基准（10 轮，P95 取 10 个样本的 nearest-rank 最大值）

| 场景 | 旧路径 P95 | SQL 下推 P95 | 加速比 | 契约 |
|---|---:|---:|---:|---|
| 5k，default `limit=50` | 349.1ms | 142.6ms | 2.45x | total=5000，top10 一致 |
| 5k，`status=pending` | 395.0ms | 114.7ms | 3.44x | total=5000，top10 一致 |
| 20k，default `limit=50` | 2487.5ms | 657.8ms | 3.78x | total=20000，top10 一致 |
| 20k，`status=pending` | 1766.5ms | 1154.3ms | 1.53x | total=20000，top10 一致 |

说明：

- 5k/20k 的 `same_total`、`same_top10` 均为 `true`，`counts.pending` 与 `total` 一致。
- 20k `status=pending` 的加速比低于 default，原因是该路径需额外执行一次全量状态计数 SQL，且本机 10 轮样本存在 CPU 调度抖动；其 `p50` 为 776.3ms。该场景仍保持契约一致，未因优化改变排序或计数。
- 窗口函数改写后，1k 候选的 `_query_rows` 由约 0.42s 降至约 0.044s；5k 旧路径整体由约 9s 量级降至亚秒级，因此上表“旧路径”已是优化后的基线，下推收益只体现剩余的全量物化与 Python 排序/计数成本。

## 本次回写

- 代码提交：`a01a7bb0111367c73269ce6f2313f2f4b6dab967`（下推分页与计数）、`536cfa5`（窗口函数、混合状态契约测试、5k/20k 基准）。
- 基准产物：`scripts/perf/queue_page_t06886.py`、`scripts/perf/out/queue_t06886_5k.json`、`scripts/perf/out/queue_t06886_20k.json`。
- 回归：`tests/test_opportunities_queue.py` 15 passed。
- 已 `mtask_link_git_commit` 回写上述提交；本结果回传后执行 `progress done`，并将 T06886 标注 done/verified（验证等级为命令层 API 测试 + 基准断言，无 UI 改动）。
