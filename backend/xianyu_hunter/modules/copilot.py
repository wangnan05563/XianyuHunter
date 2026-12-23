"""FR-28 AI 副驾（只读）问答链路

口径：
- 自然语言查机会、价格、账号、执行 —— 四类只读工具白名单，无任何写操作；
- 回答带数据来源 —— 每个工具结果附 sources chip（表、范围、行数、查询时间）；
- 不编造数据 —— LLM 仅做措辞组织；LLM 不可用/超时则模板直出真实查询结果（degraded）；
- 工具超时 8 秒降级 —— LLM 调用整体 8s 硬超时，超时即降级，不重试。
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

import httpx
from sqlalchemy import select, func, text

from xianyu_hunter.infra.db_models import (
    Base,
    ProxyRow,  # noqa: F401  # 仅确保元数据完整
)
from xianyu_hunter.infra import db_models as _db


# LLM 单次调用硬超时（秒）：连接 3s + 读取 8s，整体再包一层 8s 预算
LLM_BUDGET_SEC = 8.0
LLM_CONNECT_TIMEOUT = 3.0
LLM_READ_TIMEOUT = 8.0

# 输出层脱敏列：无论任何工具，命中即从返回行剔除
SENSITIVE_COLUMNS = {"cookies", "cookie", "password", "api_key", "token", "secret"}


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _parse_llm_decision(text: str) -> dict[str, Any]:
    """解析 LLM 返回的 JSON；兼容 Markdown 代码围栏与前后说明文字。

    真实模型（如 agnes-3.0-flash）常把 JSON 包在 ```json ... ``` 中，
    直接 json.loads 会触发整次降级；该兼容不改变白名单过滤与降级语义。
    """
    raw = (text or "").strip()
    candidates = [raw]
    fenced = re.search(r"```(?:json|JSON)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    if fenced:
        candidates.insert(0, fenced.group(1))
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        candidates.append(raw[start:end + 1])
    last_err: Exception | None = None
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError as exc:
            last_err = exc
            continue
        if isinstance(obj, dict):
            return obj
    raise last_err or ValueError("LLM 未返回 JSON 对象")


def _safe_rows(rows, columns) -> tuple[list[dict[str, Any]], list[str]]:
    """ORM 行转 dict，剔除敏感列；返回 (rows, stripped_cols)"""
    hidden = [c for c in columns if c.lower() in SENSITIVE_COLUMNS]
    keep = [c for c in columns if c not in hidden]
    out = []
    for r in rows:
        d = {}
        for c in keep:
            v = getattr(r, c, None)
            if isinstance(v, datetime):
                v = v.isoformat(timespec="seconds")
            d[c] = v
        out.append(d)
    return out, hidden


def _table(name: str):
    return Base.metadata.tables[name]


# ---------------- 只读工具（白名单） ----------------

_OPPORTUNITY_STATUSES = ("pending", "observing", "needs_review", "executed", "missed")
_OPPORTUNITY_STATUS_LABELS = {
    "pending": "待决策",
    "observing": "观察",
    "needs_review": "需核验",
    "executed": "已执行",
    "missed": "已错过",
}


def _opportunity_queue_sql() -> str:
    """机会队列投影（与 /api/opportunities 状态口径一致）。

    T08712：只查 opportunity_views 会把「保存筛选」误当成机会本体，
    导致有 3 条待决策时副驾仍回答 0。这里直接复用 items + 最新评估 +
    opportunity_states 的投影口径，输出状态计数与 top N 明细。
    """
    return """
    WITH latest AS (
        SELECT item_id, score, risk_level, evaluated_at
        FROM (
            SELECT e.item_id, e.score, e.risk_level, e.created_at AS evaluated_at,
                   ROW_NUMBER() OVER (
                       PARTITION BY e.item_id ORDER BY e.created_at DESC, e.id DESC
                   ) AS _rn
            FROM evaluations e
            WHERE e.user_id = :uid
        )
        WHERE _rn = 1
    ),
    stats AS (
        SELECT
            i.id AS item_id,
            i.title,
            i.price,
            i.is_sold,
            i.first_seen,
            t.max_price,
            l.score,
            s.status AS override_status,
            MAX(
                COALESCE(julianday(:now) - julianday(i.first_seen), 0.0),
                0.0
            ) AS age_days,
            CASE
                WHEN t.max_price IS NULL THEN 0.0
                ELSE ROUND(MAX(t.max_price - COALESCE(i.price, 0.0), 0.0), 2)
            END AS saving,
            CASE WHEN EXISTS (
                SELECT 1 FROM orders o
                WHERE o.item_id = i.id
                  AND o.user_id = :uid
                  AND o.type = 'real'
                  AND o.status IN ('pending_pay', 'takeover_pending', 'succeeded')
            ) THEN 1 ELSE 0 END AS has_active_order
        FROM items i
        JOIN latest l ON l.item_id = i.id
        LEFT JOIN tasks t ON t.id = i.task_id AND t.user_id = :uid
        LEFT JOIN opportunity_states s ON s.item_id = i.id AND s.user_id = :uid
        WHERE i.user_id = :uid
          AND l.risk_level = 'low'
    ),
    base AS (
        SELECT
            stats.*,
            CASE
                WHEN has_active_order = 1 THEN 'executed'
                WHEN COALESCE(is_sold, 0) <> 0 THEN 'missed'
                WHEN age_days > 30 THEN 'missed'
                WHEN override_status = 'ignored' THEN 'missed'
                WHEN override_status = 'observing' THEN 'observing'
                WHEN COALESCE(score, 0) < 70 THEN 'needs_review'
                WHEN max_price IS NULL THEN 'needs_review'
                WHEN price > max_price THEN 'needs_review'
                ELSE 'pending'
            END AS status,
            ROUND(
                saving * MIN(MAX(COALESCE(score, 0) / 100.0, 0.0), 1.0)
                * MAX(0.05, ROUND(1.0 / (1.0 + age_days / 7.0), 4)),
                4
            ) AS rank_score
        FROM stats
    )
    SELECT item_id, title, price, max_price, saving, score, status, rank_score
    FROM base
    ORDER BY rank_score DESC, item_id ASC
    LIMIT :top_n
    """


def _opportunity_counts_sql() -> str:
    # 与 _opportunity_queue_sql 共用同一投影，只取状态计数
    queue_sql = _opportunity_queue_sql()
    body = queue_sql.split("SELECT item_id, title", 1)[0]
    return body + """
    SELECT status, COUNT(*) AS cnt
    FROM base
    GROUP BY status
    """


def tool_opportunities(engine, args: dict) -> dict:
    """查询机会队列投影 + 已保存视图定义（只读）。

    T08712：返回待决策/观察/需核验/已执行/已错过计数与 top N 明细，
    来源同时保留 opportunity_states（队列投影）与 opportunity_views（保存视图）。
    """
    top_n = max(1, min(int(args.get("top_n", 10)), 50))
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    t = _table("opportunity_views")
    cols = [c.name for c in t.columns]
    with engine.connect() as conn:
        view_total = conn.execute(select(func.count()).select_from(t)).scalar() or 0
        view_rows = conn.execute(
            t.select().order_by(t.c.updated_at.desc()).limit(top_n)
        ).all()
        status_rows = conn.execute(
            text(_opportunity_counts_sql()), {"uid": "default", "now": now}
        ).all()
        queue_rows = conn.execute(
            text(_opportunity_queue_sql()),
            {"uid": "default", "now": now, "top_n": top_n},
        ).all()

    counts = dict.fromkeys(_OPPORTUNITY_STATUSES, 0)
    for row in status_rows:
        if row[0] in counts:
            counts[row[0]] = int(row[1] or 0)
    queue_total = sum(counts.values())
    queue = [{
        "item_id": r[0],
        "title": r[1],
        "price": float(r[2]) if r[2] is not None else None,
        "target_price": float(r[3]) if r[3] is not None else None,
        "saving": float(r[4]) if r[4] is not None else None,
        "score": float(r[5]) if r[5] is not None else None,
        "status": r[6],
        "status_label": _OPPORTUNITY_STATUS_LABELS.get(r[6], r[6]),
    } for r in queue_rows]

    views, stripped = _safe_rows(view_rows, cols)
    count_text = "、".join(
        f"{_OPPORTUNITY_STATUS_LABELS[s]} {counts[s]}" for s in _OPPORTUNITY_STATUSES
    )
    if queue_total:
        summary = f"机会队列共 {queue_total} 个：{count_text}。"
        if queue:
            summary += f"按预期收益排序返回前 {len(queue)} 条。"
    else:
        summary = "机会队列当前为 0 个（空库或尚无低风险候选）。"
    if view_total:
        summary += f"另有已保存机会视图 {view_total} 个。"

    return {
        "summary": summary,
        "data": queue,
        "counts": counts,
        "views": views,
        "sources": [
            {
                "kind": "table", "table": "opportunity_states",
                "scope": "items + 最新评估 + 机会状态覆盖的队列投影",
                "rows": queue_total, "queried_at": _utcnow_iso(),
            },
            {
                "kind": "table", "table": "opportunity_views",
                "scope": f"按 updated_at 倒序 top {top_n}",
                "rows": view_total, "queried_at": _utcnow_iso(),
            },
        ],
        "stripped_columns": stripped,
    }


def tool_prices(engine, args: dict) -> dict:
    """查询价格历史聚合：可按 item_id 过滤"""
    item_id = args.get("item_id")
    t = _table("price_history")
    with engine.connect() as conn:
        stmt = select(
            t.c.item_id,
            func.count(t.c.id), func.min(t.c.price),
            func.max(t.c.price), func.avg(t.c.price),
            func.max(t.c.captured_at),
        )
        if item_id:
            stmt = stmt.where(t.c.item_id == item_id)
        stmt = stmt.group_by(t.c.item_id).order_by(func.count(t.c.id).desc()).limit(10)
        agg = conn.execute(stmt).all()
        items = [{
            "item_id": a[0], "samples": a[1],
            "min_price": float(a[2]) if a[2] is not None else None,
            "max_price": float(a[3]) if a[3] is not None else None,
            "avg_price": round(float(a[4]), 2) if a[4] is not None else None,
            "last_captured_at": a[5].isoformat(timespec="seconds") if isinstance(a[5], datetime) else a[5],
        } for a in agg]
    return {
        "summary": (f"查到 {len(items)} 个商品的价格历史"
                    + (f"（item={item_id}）" if item_id else "（按样本数 top 10）") + "。"),
        "data": items,
        "sources": [{
            "kind": "table", "table": "price_history",
            "scope": f"item_id={item_id}" if item_id else "聚合 top 10 商品",
            "rows": len(items), "queried_at": _utcnow_iso(),
        }],
        "stripped_columns": [],
    }


def tool_accounts(engine, args: dict) -> dict:
    """查询账号状态矩阵（cookie 等敏感列强制脱敏，绝不外露）"""
    t = _table("accounts")
    cols = [c.name for c in t.columns]
    with engine.connect() as conn:
        total = conn.execute(select(func.count()).select_from(t)).scalar() or 0
        by_status = dict(conn.execute(
            select(t.c.status, func.count()).group_by(t.c.status)
        ).all())
        rows = conn.execute(t.select().order_by(t.c.last_used_at.desc()).limit(10)).all()
    data, stripped = _safe_rows(rows, cols)
    return {
        "summary": f"账号共 {total} 个，状态分布 {by_status}。敏感列已脱敏：{stripped or '无'}",
        "data": data,
        "sources": [{
            "kind": "table", "table": "accounts",
            "scope": "状态分布 + 最近使用 top 10（脱敏）",
            "rows": total, "queried_at": _utcnow_iso(),
        }],
        "stripped_columns": stripped,
    }


def tool_execution(engine, args: dict) -> dict:
    """查询执行面：任务状态分布 + 近 24h 事件分级计数"""
    tasks_t = _table("tasks")
    events_t = _table("events")
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None)
    # events.created_at 为 naive UTC，与库内约定一致做 naive 比较
    from datetime import timedelta
    cutoff -= timedelta(hours=24)
    with engine.connect() as conn:
        n_tasks = conn.execute(select(func.count()).select_from(tasks_t)).scalar() or 0
        task_status: dict[str, int] = {}
        if "status" in [c.name for c in tasks_t.columns]:
            task_status = dict(conn.execute(
                select(tasks_t.c.status, func.count()).group_by(tasks_t.c.status)
            ).all())
        levels = dict(conn.execute(
            select(events_t.c.level, func.count())
            .where(events_t.c.created_at >= cutoff)
            .group_by(events_t.c.level)
        ).all())
        recent_errors = conn.execute(
            select(events_t)
            .where(events_t.c.level.in_(["error", "warning", "critical"]))
            .where(events_t.c.created_at >= cutoff)
            .order_by(events_t.c.created_at.desc()).limit(5)
        ).all()
    err_cols = [c.name for c in events_t.columns]
    errs, _ = _safe_rows(recent_errors, err_cols)
    return {
        "summary": (f"任务共 {n_tasks} 个，状态分布 {task_status or '（无 status 列）'}；"
                    f"近 24h 事件分级 {levels or '无'}。"),
        "data": {"task_status": task_status, "events_24h": levels, "recent_problems": errs},
        "sources": [
            {"kind": "table", "table": "tasks", "scope": "状态分布",
             "rows": n_tasks, "queried_at": _utcnow_iso()},
            {"kind": "table", "table": "events", "scope": "近 24h error/warning/critical top 5",
             "rows": sum(levels.values()), "queried_at": _utcnow_iso()},
        ],
        "stripped_columns": [],
    }


@dataclass
class ReadOnlyTool:
    name: str
    domain: str
    description: str
    keywords: list[str] = field(default_factory=list)
    handler: Callable = staticmethod(lambda *a: None)  # type: ignore[assignment]


TOOLS: list[ReadOnlyTool] = [
    ReadOnlyTool("query_opportunities", "opportunities",
                 "查询机会队列（待决策/观察/需核验等计数与明细）及已保存视图",
                 ["机会", "待决策", "观察", "需核验", "视图", "opportunity", "筛选方案"], tool_opportunities),
    ReadOnlyTool("query_prices", "prices",
                 "查询商品价格历史（样本数/最低/最高/均价）",
                 ["价格", "降价", "多少钱", "price", "行情"], tool_prices),
    ReadOnlyTool("query_accounts", "accounts",
                 "查询账号数量与健康状态（敏感信息脱敏）",
                 ["账号", "account", "cookie", "登录态"], tool_accounts),
    ReadOnlyTool("query_execution", "execution",
                 "查询任务执行状态与近 24h 异常事件",
                 ["执行", "任务", "运行", "失败", "报错", "task", "状态"], tool_execution),
]

WHITELIST = {t.name for t in TOOLS}


# ---------------- 提案工具（FR-30 联动，与只读工具分层） ----------------

@dataclass(frozen=True)
class ProposalTool:
    """propose_* 工具：只生成待确认提案，永不直接写配置。"""
    name: str
    kind: str
    description: str
    keywords: tuple[str, ...] = ()


PROPOSAL_TOOLS: tuple[ProposalTool, ...] = (
    ProposalTool(
        "propose_config_change", "config_change",
        "生成配置修改提案；返回 diff/影响/撤销与一次性确认令牌，未确认不写配置",
        ("修改配置", "改配置", "调整配置", "配置改", "设为", "改成"),
    ),
    ProposalTool(
        "propose_task_pause", "task_pause",
        "生成暂停任务提案；需用户到提案审批中心确认后才暂停",
        ("暂停任务", "停掉任务", "暂停采集", "停止任务"),
    ),
    ProposalTool(
        "propose_dry_run", "dry_run",
        "生成商品演练提案；只登记 dry_run 订单，不启动真实浏览器链路",
        ("演练", "dry run", "dry-run", "试跑"),
    ),
)

PROPOSAL_WHITELIST = {t.name for t in PROPOSAL_TOOLS}
_KIND_LABELS = {"config_change": "配置修改", "task_pause": "任务暂停", "dry_run": "演练"}


@dataclass
class ProposalIntent:
    tool: str
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
    error: str = ""


_TASK_ID_RE = re.compile(
    r"(?:任务(?:\s*ID)?|task(?:_id)?)\s*[:：=]?\s*([a-z0-9][a-z0-9_-]{1,63})",
    re.IGNORECASE,
)
_ITEM_IDS_RE = re.compile(
    r"(?:商品(?:\s*ID(?:s)?)?|item(?:_ids?)?)\s*[:：=]?\s*"
    r"([A-Za-z0-9][A-Za-z0-9_\-、,，和及\s]*)",
    re.IGNORECASE,
)
_PATCH_JSON_RE = re.compile(r"(?:patch|补丁)\s*[:：=]?\s*(\{.*\})", re.IGNORECASE | re.DOTALL)
_CONFIG_SET_RE = re.compile(
    r"(?:配置|config)\s*(?:项)?\s*([A-Za-z0-9_.-]+)\s*"
    r"(?:改为|设为|设置成|改成|调整到|=)\s*([^\s，。；]+)",
    re.IGNORECASE,
)


def _extract_task_id(text: str) -> str | None:
    m = _TASK_ID_RE.search(text)
    if not m:
        return None
    value = m.group(1).strip()
    # “任务状态”这类普通词不应被当成 ID
    if value.casefold() in {"状态", "status", "列表", "list"}:
        return None
    return value


def _extract_item_ids(text: str) -> list[str]:
    m = _ITEM_IDS_RE.search(text)
    if not m:
        return []
    raw = m.group(1).strip()
    parts = [p.strip() for p in re.split(r"[、,，\s]+|和|及", raw) if p.strip()]
    return [p for p in parts if p.casefold() not in {"和", "及"}]


def _coerce_scalar(raw: str) -> Any:
    value = raw.strip().strip('"\'“”')
    low = value.casefold()
    if low in {"true", "false"}:
        return low == "true"
    if low in {"null", "none"}:
        return None
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return value


def _nested_patch(dotted: str, value: Any) -> dict:
    parts = [p for p in dotted.split(".") if p]
    patch: dict[str, Any] = {}
    node = patch
    for part in parts[:-1]:
        node = node.setdefault(part, {})
    node[parts[-1]] = value
    return patch


def _parse_dry_run_intent(q: str) -> ProposalIntent:
    ids = _extract_item_ids(q)
    if not ids:
        return ProposalIntent(
            "propose_dry_run", "dry_run",
            error="请提供要演练的商品 ID（例如：对商品 item-1、item-2 发起演练）。",
        )
    return ProposalIntent("propose_dry_run", "dry_run", {"item_ids": ids})


def _parse_task_pause_intent(q: str) -> ProposalIntent:
    task_id = _extract_task_id(q)
    if not task_id:
        return ProposalIntent(
            "propose_task_pause", "task_pause",
            error="请提供要暂停的任务 ID（例如：暂停任务 task-1）。",
        )
    return ProposalIntent("propose_task_pause", "task_pause", {"task_id": task_id})


def _parse_config_change_intent(q: str) -> ProposalIntent:
    patch_match = _PATCH_JSON_RE.search(q)
    if patch_match:
        try:
            patch = json.loads(patch_match.group(1))
        except json.JSONDecodeError:
            return ProposalIntent(
                "propose_config_change", "config_change",
                error="配置 patch 不是合法 JSON，请检查后重试。",
            )
        if not isinstance(patch, dict) or not patch:
            return ProposalIntent(
                "propose_config_change", "config_change",
                error="配置 patch 必须是非空 JSON 对象。",
            )
        return ProposalIntent("propose_config_change", "config_change", {"patch": patch})

    set_match = _CONFIG_SET_RE.search(q)
    if set_match:
        path = set_match.group(1).strip(".")
        if not path:
            return ProposalIntent(
                "propose_config_change", "config_change",
                error="请提供配置项路径，例如：把配置 eval.pass_score 改为 70。",
            )
        return ProposalIntent(
            "propose_config_change", "config_change",
            {"patch": _nested_patch(path, _coerce_scalar(set_match.group(2)))},
        )
    return ProposalIntent(
        "propose_config_change", "config_change",
        error="请提供配置项与目标值，例如：把配置 eval.pass_score 改为 70。",
    )


def extract_proposal_intent(question: str) -> ProposalIntent | None:
    """关键词降级路由：无 LLM 时也能把三类自然语言意图转成提案参数。

    返回 None 表示不是提案意图，继续走只读问答。
    """
    q = (question or "").strip()
    if not q:
        return None
    low = q.casefold()

    if any(k in low for k in ("演练", "dry run", "dry-run", "试跑")):
        return _parse_dry_run_intent(q)

    if "暂停" in q and ("任务" in q or "task" in low):
        return _parse_task_pause_intent(q)

    if ("配置" in q or "config" in low) and any(
        k in q for k in ("改为", "设为", "设置成", "改成", "调整到", "patch", "补丁", "=")
    ):
        return _parse_config_change_intent(q)

    return None


def route_by_keywords(question: str) -> list[ReadOnlyTool]:
    """降级通道：关键词路由。无命中 → 全量四工具概览。"""
    q = question.lower()
    hit = [t for t in TOOLS if any(k.lower() in q for k in t.keywords)]
    return hit or list(TOOLS)


def _format_template_row(d: Any) -> str | None:
    if not isinstance(d, dict) or not d.get("item_id"):
        return None
    if "samples" in d and "avg_price" in d:
        return (
            f"    {d['item_id']}: {d['samples']} 条样本，"
            f"均价 {d['avg_price']}（{d['min_price']} ~ {d['max_price']}）"
        )
    if "status_label" in d:
        return (
            f"    {d['item_id']}: {d.get('title') or '未命名'}，"
            f"价格 {d.get('price')}，目标价 {d.get('target_price')}，"
            f"预计可省 {d.get('saving')}，{d['status_label']}"
        )
    return None


def _template_answer(results: dict[str, dict], degraded: bool) -> str:
    lines = []
    for _name, r in results.items():
        lines.append(f"· {r['summary']}")
        rows = r["data"] if isinstance(r["data"], list) else []
        for d in rows[:3]:
            row_text = _format_template_row(d)
            if row_text:
                lines.append(row_text)
    if not lines:
        return "没有查到相关数据。"
    body = "\n".join(lines)
    if degraded:
        return f"{body}\n（AI 摘要不可用，以下为数据库直查结果）"
    return body


@dataclass
class ReadOnlyCopilot:
    """只读副驾服务：LLM 可选注入；llm=None 或调用失败/超时 → 模板降级"""
    engine: Any
    llm: Callable[[str, dict], dict] | None = None  # (question, tools_desc) -> {"tool_names": [...]}；answer 不作为结论
    llm_timeout_sec: float = LLM_BUDGET_SEC

    # ---- LLM 通道 ----
    def _default_llm(self, question: str, tools_desc: dict) -> dict:
        from xianyu_hunter.config import get_settings
        s = get_settings()
        if not s.openai_api_key:
            raise RuntimeError("openai_api_key 未配置")
        resp = httpx.post(
            f"{s.openai_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {s.openai_api_key}"},
            timeout=httpx.Timeout(connect=LLM_CONNECT_TIMEOUT, read=self.llm_timeout_sec,
                                  write=5.0, pool=5.0),
            json={
                "model": s.openai_model,
                "messages": [
                    {"role": "system", "content": (
                        "你是只读数据副驾。仅可从白名单工具中选择回答所需工具："
                        + json.dumps(tools_desc, ensure_ascii=False)
                        + '。只输出 JSON（不要 Markdown 代码块）：{"tool_names": [...], "answer": "中文摘要，'
                        "仅复述工具将返回的事实，不得编造数字。\"}")},
                    {"role": "user", "content": question},
                ],
                "temperature": 0.1,
            },
        )
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
        parsed = _parse_llm_decision(text)
        names = [n for n in parsed.get("tool_names", []) if n in WHITELIST]
        return {"tool_names": names, "answer": parsed.get("answer", "")}

    def ask(self, question: str, top_n: int = 5) -> dict[str, Any]:
        started = time.monotonic()
        question = (question or "").strip()
        if not question:
            return {"answer": "请输入问题。", "sources": [], "degraded": False,
                    "tools_used": [], "latency_ms": 0}
        tools_desc = {t.name: t.description for t in TOOLS}
        degraded = False
        chosen: list[ReadOnlyTool] = []
        try:
            llm_fn = self.llm or self._default_llm
            decision = llm_fn(question, tools_desc)
            names = [n for n in decision.get("tool_names", []) if n in WHITELIST]
            chosen = [t for t in TOOLS if t.name in names]
        except Exception:  # noqa: BLE001 —— 任何 LLM 失败均降级，不重试
            degraded = True
            chosen = route_by_keywords(question)
        if not chosen:
            chosen = route_by_keywords(question)

        results: dict[str, dict] = {}
        sources: list[dict] = []
        for t in chosen:
            r = t.handler(self.engine, {"top_n": top_n, "item_id": None})
            results[t.name] = r
            sources.extend(r["sources"])

        # LLM 预执行阶段只负责选题，尚未看到工具数据；其 answer 只是“将去查询”的承诺，
        # 直接采用会造成“回答无数字/来源”甚至编造。结论统一由工具真实结果生成。
        answer = _template_answer(results, degraded)
        return {
            "answer": answer,
            "sources": sources,
            "degraded": degraded,
            "tools_used": list(results),
            "details": {name: r["data"] for name, r in results.items()},
            "latency_ms": int((time.monotonic() - started) * 1000),
        }

    def list_tools(self) -> list[dict]:
        return [{"name": t.name, "domain": t.domain, "description": t.description}
                for t in TOOLS]


class ProposalCopilot:
    """FR-30 联动：只读副驾 + 提案意图入口。

    分层约定：
    - 只读问答完全复用 ReadOnlyCopilot，行为与 FR-28 一致；
    - 命中 propose_* 意图时只调用 ProposalEngine.generate 登记 pending 提案，
      不调用 confirm，不直接写配置；令牌只回显给用户，由用户到提案中心确认。
    """

    def __init__(self, readonly: ReadOnlyCopilot, proposal_engine: Any | None):
        self.readonly = readonly
        self.proposal_engine = proposal_engine

    def ask(self, question: str, top_n: int = 5, user_id: str = "default") -> dict[str, Any]:
        started = time.monotonic()
        intent = extract_proposal_intent(question)
        if intent is None:
            result = self.readonly.ask(question, top_n=top_n)
            result["proposal"] = None
            result["intent"] = None
            result["requires_confirmation"] = False
            return result

        if intent.error:
            return {
                "answer": intent.error,
                "sources": [],
                "degraded": False,
                "tools_used": [],
                "details": {},
                "proposal": None,
                "proposal_error": intent.error,
                "intent": intent.tool,
                "requires_confirmation": False,
                "latency_ms": int((time.monotonic() - started) * 1000),
            }

        if self.proposal_engine is None:
            error = "提案引擎未就绪，无法生成提案。"
            return {
                "answer": error,
                "sources": [],
                "degraded": False,
                "tools_used": [],
                "details": {},
                "proposal": None,
                "proposal_error": error,
                "intent": intent.tool,
                "requires_confirmation": False,
                "latency_ms": int((time.monotonic() - started) * 1000),
            }

        from xianyu_hunter.modules.proposal import ProposalError

        try:
            proposal = self.proposal_engine.generate(
                user_id, intent.kind, intent.payload, source="copilot",
            )
        except ProposalError as e:
            return {
                "answer": f"提案未生成：{e}",
                "sources": [],
                "degraded": False,
                "tools_used": [],
                "details": {},
                "proposal": None,
                "proposal_error": str(e),
                "intent": intent.tool,
                "requires_confirmation": False,
                "latency_ms": int((time.monotonic() - started) * 1000),
            }

        label = _KIND_LABELS.get(intent.kind, intent.kind)
        return {
            "answer": (
                f"已生成{label}提案「{proposal['title']}」，当前状态 pending。"
                "确认令牌只在本次响应返回，请到提案审批中心粘贴令牌确认；"
                "副驾不会代你执行，未确认前不会写入任何配置。"
            ),
            "sources": [],
            "degraded": False,
            "tools_used": [],
            "details": {},
            "proposal": proposal,
            "intent": intent.tool,
            "requires_confirmation": True,
            "latency_ms": int((time.monotonic() - started) * 1000),
        }

    def list_tools(self) -> list[dict]:
        return self.readonly.list_tools()

    def list_proposal_tools(self) -> list[dict]:
        return [{"name": t.name, "kind": t.kind, "description": t.description}
                for t in PROPOSAL_TOOLS]
