"""统一机会队列 API（FR-02）

端点：
- GET    /api/opportunities                 机会队列（筛选/排序/分页/保存视图）
- POST   /api/opportunities/batch             批量决策（观察/忽略/演练/批准，批准前逐条服务端检查）
- GET    /api/opportunities/{item_id}/detail 机会详情（价格/基准/卖家/风险/轨迹/同类）
- PATCH  /api/opportunities/{item_id}/status 人工状态（待决策/观察）
- GET    /api/opportunities/views            保存视图列表
- POST   /api/opportunities/views            保存/覆盖视图
- DELETE /api/opportunities/views/{view_id}  删除视图

投影口径：
- 机会来自「评估通过」的商品：取每个商品最新一条评估，只保留 risk_level='low'；
- 同一商品永远只出一行（latest CTE 按 item_id 去重）；
- 状态优先级：真实执行中/成功订单 > 已售/超过 30 天 > 人工忽略 > 人工观察 > 评分/目标价不达标 > 待决策。
- 批量决策：观察写入 observing；忽略写入 ignored 并投影为 missed；演练写入 dry_run 订单；
  批准只写入 approved 决策与审计，不在此接口直接下单，执行由行动中心承接。

排序可解释：
- expected_saving = max(任务最高可接受价 - 当前价, 0)
- confidence = 最新评分 / 100
- freshness = 1 / (1 + 首见天数 / 7)（最低 0.05）
- rank_score = expected_saving * confidence * freshness
"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select, text as sa_text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from xianyu_hunter.container import Container
from xianyu_hunter.domain.item import ItemDetail
from xianyu_hunter.domain.order import OrderStatus
from xianyu_hunter.domain.seller import SellerProfile
from xianyu_hunter.modules.decision_explain import (
    DISCLAIMER,
    counterfactual,
    explain_decision,
)
from xianyu_hunter.modules.evaluator import Evaluator, PriceRange
from xianyu_hunter.infra.db_models import (
    EvaluationRow,
    OpportunityActionRow,
    OrderRow,
    OpportunityStateRow,
    OpportunityViewRow,
    _utcnow,
)
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/opportunities", tags=["opportunities"])

# 多处复用的展示文案与路由常量
_LABEL_OBSERVING = '已加入观察'
_ROUTE_OPPORTUNITIES = '/opportunities'
_LABEL_CONSISTENCY = '商品一致性'
_ERR_OPPORTUNITY_NOT_FOUND = '机会不存在或尚未完成评估'

_STATUS_LABELS = {
    "pending": "待决策",
    "observing": "观察",
    "needs_review": "需核验",
    "executed": "已执行",
    "missed": "已错过",
}
_ALLOWED_SORTS = {"score", "saving", "freshness", "confidence", "price_asc", "first_seen"}
_ALLOWED_STATUS = {"pending", "observing", "needs_review", "executed", "missed"}
_BATCH_MAX_ITEMS = 50
_BATCH_ACTION_LABELS = {
    "observe": "加入观察",
    "ignore": "忽略",
    "dry_run": "发起演练",
    "approve": "批准执行",
}
_BATCH_DECISION_LABELS = {
    "approved": "已批准待执行",
    "dry_run": "演练已登记",
    "ignored": "已忽略",
}
_SORT_LABELS = {
    "score": "综合排序（预期收益 × 可信度 × 新鲜度）",
    "saving": "预计可省金额",
    "freshness": "新鲜度（首见越近越前）",
    "confidence": "可信度（评分越高越前）",
    "price_asc": "价格从低到高",
    "first_seen": "首见时间从新到旧",
}
# 已进入执行链/已完成的状态：这些机会不再可决策
_ACTIVE_ORDER_PARAMS = {
    "pending_pay": OrderStatus.PENDING_PAY.value,
    "takeover_pending": OrderStatus.TAKEOVER_PENDING.value,
    "succeeded": OrderStatus.SUCCEEDED.value,
}

# 30 天未决策视为已错过：与 freshness 半衰期（7 天）配合，避免队列被僵尸机会撑满
_MISSED_AFTER_DAYS = 30
# 评分低于 70 不直接给「批准」，先进入需核验，避免低可信度机会被批量批准
_REVIEW_SCORE_THRESHOLD = 70
# 候选量超过该阈值才启用 SQL 下推分页：1000 条内保持原有全量投影路径，
# 避免小库排序/计数口径发生任何变化（T06886 边界）。
_QUEUE_PUSHDOWN_THRESHOLD = 1000

_RISK_LABELS = {
    "low": "低风险",
    "medium": "中风险",
    "high": "高风险",
    "extreme": "极高风险",
    "unknown": "数据不足",
}
_RISK_ACTIONS = {
    "low": "可进入批量决策；出手前核对卖家最近评价与发货地",
    "medium": "先核验卖家近 30 天在售与差评，再决定是否出价",
    "high": "建议暂不交易；先索取更多实拍与维修记录，必要时拉黑",
    "extreme": "建议立即放弃这笔交易，并拉黑/举报该卖家",
    "unknown": "数据不足，先补采卖家主页与商品详情再评估",
}
_DIMENSION_META = (
    ("professional", "专业度", 30),
    ("credit", "信用", 30),
    ("dispute", "纠纷", 25),
    ("price", "价格", 15),
)
_ORDER_STATUS_LABELS = {
    "pending_pay": "待付款",
    "takeover_pending": "待接管",
    "succeeded": "已成功",
    "failed": "失败",
    "cancelled": "已取消",
}


class OpportunityStatusUpdate(BaseModel):
    status: Literal["pending", "observing"]
    note: str | None = Field(default=None, max_length=500)


class OpportunityViewCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    filters: dict[str, Any] = Field(default_factory=dict)


class OpportunityBatchRequest(BaseModel):
    """批量决策请求。

    confirm 只对危险动作（approve）生效：前端先以 confirm=false 做服务端预检并弹二次确认，
    用户确认后再以 confirm=true 提交；服务端会重新跑一遍检查，不信任预检结果。
    """
    action: Literal["observe", "ignore", "dry_run", "approve"]
    item_ids: list[str] = Field(min_length=1, max_length=50)
    confirm: bool = False
    note: str | None = Field(default=None, max_length=500)
    request_id: str | None = Field(default=None, max_length=64)


def _resolve_user_id(request: Request) -> str:
    return getattr(request.state, "user_id", None) or "default"


def _latest_eval_sql() -> str:
    # T06886：旧写法用相关子查询逐商品找最新评估，5k 候选时退化为 O(n²)（实测单次
    # _query_rows 约 9s）。改用窗口函数一次分区排序，5k/20k 下保持线性扫描。
    return """
        SELECT item_id, score, risk_level, evaluated_at,
               dimension_scores, reject_reasons
        FROM (
            SELECT e.item_id, e.score, e.risk_level, e.created_at AS evaluated_at,
                   e.dimension_scores, e.reject_reasons,
                   ROW_NUMBER() OVER (
                       PARTITION BY e.item_id
                       ORDER BY e.created_at DESC, e.id DESC
                   ) AS _rn
            FROM evaluations e
            WHERE e.user_id = :uid
        )
        WHERE _rn = 1
    """


_QUEUE_SQL = f"""
    WITH latest AS ({_latest_eval_sql()})
    SELECT
        i.id AS item_id,
        i.title,
        i.price,
        i.thumb_url,
        i.region,
        i.want_cnt,
        i.view_cnt,
        i.first_seen,
        i.last_seen,
        i.is_sold,
        i.task_id,
        i.seller_id,
        t.name AS task_name,
        t.max_price,
        t.region AS task_region,
        l.score,
        l.risk_level,
        l.evaluated_at,
        s.status AS override_status,
        s.note AS override_note,
        s.updated_at AS override_updated_at,
        CASE WHEN EXISTS (
            SELECT 1 FROM orders o
            WHERE o.item_id = i.id
              AND o.user_id = :uid
              AND o.type = 'real'
              AND o.status IN (:pending_pay, :takeover_pending, :succeeded)
        ) THEN 1 ELSE 0 END AS has_active_order
    FROM items i
    JOIN latest l ON l.item_id = i.id
    LEFT JOIN tasks t ON t.id = i.task_id AND t.user_id = :uid
    LEFT JOIN opportunity_states s ON s.item_id = i.id AND s.user_id = :uid
    WHERE i.user_id = :uid
      AND l.risk_level = 'low'
"""

_DETAIL_SQL = f"""
    WITH latest AS ({_latest_eval_sql()})
    SELECT
        i.id AS item_id,
        i.title,
        i.price,
        i.thumb_url,
        i.image_urls,
        i.description,
        i.region,
        i.want_cnt,
        i.view_cnt,
        i.first_seen,
        i.last_seen,
        i.sold_detected_at,
        i.is_sold,
        i.task_id,
        i.seller_id,
        t.name AS task_name,
        t.max_price,
        l.score,
        l.risk_level,
        l.dimension_scores,
        l.reject_reasons,
        l.evaluated_at,
        s.status AS override_status,
        s.note AS override_note,
        s.updated_at AS override_updated_at,
        CASE WHEN EXISTS (
            SELECT 1 FROM orders o
            WHERE o.item_id = i.id
              AND o.user_id = :uid
              AND o.type = 'real'
              AND o.status IN (:pending_pay, :takeover_pending, :succeeded)
        ) THEN 1 ELSE 0 END AS has_active_order
    FROM items i
    JOIN latest l ON l.item_id = i.id
    LEFT JOIN tasks t ON t.id = i.task_id AND t.user_id = :uid
    LEFT JOIN opportunity_states s ON s.item_id = i.id AND s.user_id = :uid
    WHERE i.user_id = :uid AND i.id = :item_id
    LIMIT 1
"""


# T06886：候选量 >1000 时使用 SQL 下推列，避免把 2 万行全量物化到 Python 再过滤。
# stats 先算可下推的派生列，base 再补 freshness/rank_score/派生状态；
# 状态口径与 _project 的优先级严格对齐（执行订单 > 已售/超期 > 忽略 > 观察 > 评分/目标价 > 待决策）。
_QUEUE_BASE_CTE = f"""
    WITH latest AS ({_latest_eval_sql()}),
    stats AS (
        SELECT
            i.rowid AS _rowid,
            i.id AS item_id,
            i.title,
            i.price,
            i.thumb_url,
            i.region,
            i.want_cnt,
            i.view_cnt,
            i.first_seen,
            i.last_seen,
            i.is_sold,
            i.task_id,
            i.seller_id,
            t.name AS task_name,
            t.max_price,
            l.score AS score,
            l.risk_level,
            l.evaluated_at,
            s.status AS override_status,
            s.note AS override_note,
            s.updated_at AS override_updated_at,
            MAX(
                COALESCE(julianday(:now) - julianday(i.first_seen), 0.0),
                0.0
            ) AS age_days,
            CASE
                WHEN t.max_price IS NULL THEN 0.0
                ELSE ROUND(MAX(t.max_price - COALESCE(i.price, 0.0), 0.0), 2)
            END AS saving,
            ROUND(MIN(MAX(COALESCE(l.score, 0) / 100.0, 0.0), 1.0), 4) AS confidence,
            CASE WHEN EXISTS (
                SELECT 1 FROM orders o
                WHERE o.item_id = i.id
                  AND o.user_id = :uid
                  AND o.type = 'real'
                  AND o.status IN (:pending_pay, :takeover_pending, :succeeded)
            ) THEN 1 ELSE 0 END AS has_active_order
        FROM items i
        JOIN latest l ON l.item_id = i.id
        LEFT JOIN tasks t ON t.id = i.task_id AND t.user_id = :uid
        LEFT JOIN opportunity_states s ON s.item_id = i.id AND s.user_id = :uid
        WHERE i.user_id = :uid
          AND l.risk_level = 'low'
          AND (:task_id IS NULL OR i.task_id = :task_id)
          AND (
              :q IS NULL
              OR instr(lower(i.title), lower(:q)) > 0
          )
    ),
    base AS (
        SELECT
            stats.*,
            MAX(
                0.05,
                ROUND(1.0 / (1.0 + age_days / 7.0), 4)
            ) AS freshness,
            ROUND(
                saving * confidence * MAX(
                    0.05,
                    ROUND(1.0 / (1.0 + age_days / 7.0), 4)
                ),
                4
            ) AS rank_score,
            CASE
                WHEN has_active_order = 1 THEN 'executed'
                WHEN COALESCE(is_sold, 0) <> 0 THEN 'missed'
                WHEN age_days > {_MISSED_AFTER_DAYS} THEN 'missed'
                WHEN override_status = 'ignored' THEN 'missed'
                WHEN override_status = 'observing' THEN 'observing'
                WHEN COALESCE(score, 0) < {_REVIEW_SCORE_THRESHOLD} THEN 'needs_review'
                WHEN max_price IS NULL THEN 'needs_review'
                WHEN price > max_price THEN 'needs_review'
                ELSE 'pending'
            END AS status
        FROM stats
    )
"""

_QUEUE_COUNTS_SQL = _QUEUE_BASE_CTE + """
    SELECT status, COUNT(*) AS cnt
    FROM base
    GROUP BY status
"""


def _queue_order_clause(sort: str, order: str) -> str | None:
    """生成白名单排序片段；返回 None 表示该排序暂不支持下推。"""
    direction = "DESC" if order == "desc" else "ASC"
    if sort == "score":
        return f"rank_score {direction}, saving {direction}, _rowid ASC"
    if sort == "saving":
        return f"saving {direction}, rank_score {direction}, _rowid ASC"
    if sort == "confidence":
        return f"confidence {direction}, rank_score {direction}, _rowid ASC"
    if sort == "price_asc":
        return "price ASC, rank_score DESC, _rowid ASC"
    if sort == "first_seen":
        return f"first_seen {direction}, rank_score {direction}, _rowid ASC"
    return None


def _queue_scope_counts(
    container: Container, user_id: str, *, task_id: str | None, q: str | None, now: datetime,
) -> dict[str, int]:
    params = {
        "uid": user_id,
        "now": now.isoformat(timespec="seconds"),
        "task_id": task_id,
        "q": q,
        **_ACTIVE_ORDER_PARAMS,
    }
    with container.repo.engine.connect() as conn:
        rows = conn.execute(sa_text(_QUEUE_COUNTS_SQL), params).mappings().all()
    counts = dict.fromkeys(_STATUS_LABELS, 0)
    for row in rows:
        status = row["status"]
        if status in counts:
            counts[status] = int(row["cnt"] or 0)
    return counts


def _query_queue_page(
    container: Container, user_id: str, *, status: str | None, task_id: str | None,
    q: str | None, now: datetime, order_clause: str, limit: int, offset: int,
) -> list[dict[str, Any]]:
    sql = _QUEUE_BASE_CTE + f"""
        SELECT *
        FROM base
        WHERE (:status IS NULL OR status = :status)
        ORDER BY {order_clause}
        LIMIT :limit OFFSET :offset
    """
    params = {
        "uid": user_id,
        "now": now.isoformat(timespec="seconds"),
        "task_id": task_id,
        "q": q,
        "status": status,
        "limit": limit,
        "offset": offset,
        **_ACTIVE_ORDER_PARAMS,
    }
    with container.repo.engine.connect() as conn:
        rows = conn.execute(sa_text(sql), params).mappings().all()
    return [dict(r) for r in rows]


def _query_rows(container: Container, user_id: str) -> list[dict[str, Any]]:
    with container.repo.engine.connect() as conn:
        rows = conn.execute(sa_text(_QUEUE_SQL), {
            "uid": user_id,
            **_ACTIVE_ORDER_PARAMS,
        }).mappings().all()
    return [dict(r) for r in rows]


def _as_naive_utc(value: Any) -> datetime | None:
    """把 SQLite 原始查询返回的时间标准化为 naive UTC。

    为什么需要兼容字符串：此 API 走 ``sa_text`` 原生 SQL，SQLite 驱动不会应用
    ORM 的 DateTime 类型处理器，``first_seen`` 会以 ``YYYY-MM-DD HH:MM:SS.ffffff``
    字符串返回；只判断 datetime 会让所有机会退化成「刚刚首见」。
    """
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.replace(tzinfo=None) if value.tzinfo else value


def _freshness(age_days: float) -> float:
    """7 天半衰式新鲜度：今天=1，7 天=0.5，30 天≈0.19，最低 0.05。"""
    return max(0.05, 1.0 / (1.0 + max(age_days, 0.0) / 7.0))


def _project_status(
    row: dict[str, Any], age_days: float, score: int, price: float,
    max_price: float | None,
) -> tuple[str, str]:
    """按业务优先级派生机会状态与可读原因。"""
    if row.get("has_active_order"):
        return "executed", "已有真实订单进入执行链"
    if row.get("is_sold"):
        return "missed", "商品已售出，错过决策窗口"
    if age_days > _MISSED_AFTER_DAYS:
        return "missed", f"首见已超过 {_MISSED_AFTER_DAYS} 天未决策"
    override_status = row.get("override_status")
    if override_status == "ignored":
        return "missed", "已人工忽略，不再进入决策队列"
    if override_status == "observing":
        return "observing", _LABEL_OBSERVING
    if score < _REVIEW_SCORE_THRESHOLD:
        return "needs_review", f"评分 {score} 低于 {_REVIEW_SCORE_THRESHOLD}"
    if max_price is None:
        return "needs_review", "任务未配置目标价，无法计算可省金额"
    if price > max_price:
        return "needs_review", "当前价高于任务目标价"
    return "pending", "评分与价格均达标"


def _project_decision(row: dict[str, Any], override_status: str | None) -> dict[str, Any] | None:
    """把人工决策覆盖态投影为前端展示结构。"""
    if override_status in _BATCH_DECISION_LABELS:
        action, label = override_status, _BATCH_DECISION_LABELS[override_status]
    elif override_status == "observing":
        action, label = "observing", _LABEL_OBSERVING
    else:
        return None
    return {
        "action": action,
        "label": label,
        "note": row.get("override_note"),
        "at": _iso_time(row.get("override_updated_at")),
    }


def _project(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    first_seen = _as_naive_utc(row.get("first_seen")) or now
    age_days = max((now - first_seen).total_seconds() / 86400.0, 0.0)
    price = round(float(row.get("price") or 0.0), 2)
    max_price = float(row["max_price"]) if row.get("max_price") is not None else None
    saving = round(max(max_price - price, 0.0), 2) if max_price is not None else 0.0
    score = int(row.get("score") or 0)
    confidence = round(max(0.0, min(score / 100.0, 1.0)), 4)
    fresh = round(_freshness(age_days), 4)
    rank_score = round(saving * confidence * fresh, 4)

    status, reason = _project_status(row, age_days, score, price, max_price)
    override_status = row.get("override_status")
    decision = _project_decision(row, override_status)

    return {
        "item_id": row["item_id"],
        "title": row.get("title") or "",
        "price": price,
        "thumb_url": row.get("thumb_url"),
        "region": row.get("region"),
        "want_cnt": int(row.get("want_cnt") or 0),
        "view_cnt": int(row.get("view_cnt") or 0),
        "first_seen": row.get("first_seen"),
        "last_seen": row.get("last_seen"),
        "age_days": round(age_days, 1),
        "task_id": row.get("task_id"),
        "task_name": row.get("task_name") or "未关联任务",
        "target_price": round(max_price, 2) if max_price is not None else None,
        "estimated_saving": saving,
        "score": score,
        "risk_level": row.get("risk_level"),
        "status": status,
        "status_label": _STATUS_LABELS[status],
        "status_reason": reason,
        "override_status": override_status,
        "override_note": row.get("override_note"),
        "decision": decision,
        "has_active_order": bool(row.get("has_active_order")),
        "sort_factors": {
            "expected_saving": saving,
            "confidence": confidence,
            "freshness": fresh,
            "rank_score": rank_score,
        },
    }


def _sort_items(items: list[dict[str, Any]], sort: str, order: str) -> list[dict[str, Any]]:
    if sort == "price_asc":
        items.sort(key=lambda x: (x["price"], -x["sort_factors"]["rank_score"]))
        return items
    reverse = order != "asc"
    if sort == "saving":
        key = lambda x: (x["estimated_saving"], x["sort_factors"]["rank_score"])
    elif sort == "freshness":
        # 用 -age_days 把「越新越前」变成升序；order=asc 时反向即「越旧越前」
        key = lambda x: (-x["age_days"], x["sort_factors"]["rank_score"])
        reverse = order != "desc"
    elif sort == "confidence":
        key = lambda x: (x["sort_factors"]["confidence"], x["sort_factors"]["rank_score"])
    elif sort == "first_seen":
        key = lambda x: (x["first_seen"] or "", x["sort_factors"]["rank_score"])
    else:  # score
        key = lambda x: (x["sort_factors"]["rank_score"], x["estimated_saving"])
    items.sort(key=key, reverse=reverse)
    return items


def _counts(items: list[dict[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(_STATUS_LABELS, 0)
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return counts


def _views(container: Container, user_id: str) -> list[dict[str, Any]]:
    with container.repo.engine.connect() as conn:
        rows = conn.execute(
            select(OpportunityViewRow)
            .where(OpportunityViewRow.user_id == user_id)
            .order_by(OpportunityViewRow.updated_at.desc())
        ).mappings().all()
    result = []
    for row in rows:
        try:
            filters = json.loads(row["filters_json"] or "{}")
        except json.JSONDecodeError:
            filters = {}
        result.append({
            "id": row["id"],
            "name": row["name"],
            "filters": filters,
            "updated_at": row["updated_at"],
        })
    return result


def _get_view(container: Container, user_id: str, view_id: str) -> dict[str, Any]:
    with container.repo.engine.connect() as conn:
        row = conn.execute(
            select(OpportunityViewRow).where(
                OpportunityViewRow.id == view_id,
                OpportunityViewRow.user_id == user_id,
            )
        ).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="视图不存在")
    try:
        filters = json.loads(row["filters_json"] or "{}")
    except json.JSONDecodeError:
        filters = {}
    return {"id": row["id"], "name": row["name"], "filters": filters, "updated_at": row["updated_at"]}


def _iso_time(value: Any) -> str | None:
    parsed = _as_naive_utc(value)
    if parsed is not None:
        return parsed.isoformat(timespec="seconds")
    return str(value) if value else None


def _money(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _pct(value: float | None) -> float | None:
    return round(value, 1) if value is not None else None


def _percentile(sorted_values: list[float], ratio: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * ratio
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def _price_benchmark(
    container: Container, user_id: str, item: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """同任务近 30 天在售样本的价格基准，样本量与窗口时间一并返回。"""
    task_id = item.get("task_id")
    cutoff = now - timedelta(days=30)
    peers = [
        row for row in _query_rows(container, user_id)
        if row.get("task_id") == task_id
        and row.get("item_id") != item.get("item_id")
        and (_as_naive_utc(row.get("last_seen")) or now) >= cutoff
    ]
    prices = sorted(
        p for p in (_money(row.get("price")) for row in peers)
        if p is not None and p > 0
    )
    current = _money(item.get("price"))
    if not prices or current is None:
        return {
            "sample_size": len(prices),
            "window_days": 30,
            "as_of": now.isoformat(timespec="seconds"),
            "median_price": None,
            "low_price": None,
            "high_price": None,
            "p25_price": None,
            "p75_price": None,
            "delta_pct": None,
            "note": "同款近 30 天在售样本不足，暂不形成价格结论",
        }
    median_price = round(median(prices), 2)
    delta_pct = round((current - median_price) / median_price * 100.0, 1) if median_price else None
    return {
        "sample_size": len(prices),
        "window_days": 30,
        "as_of": now.isoformat(timespec="seconds"),
        "median_price": median_price,
        "low_price": round(prices[0], 2),
        "high_price": round(prices[-1], 2),
        "p25_price": round(_percentile(prices, 0.25), 2),
        "p75_price": round(_percentile(prices, 0.75), 2),
        "delta_pct": delta_pct,
        "note": (
            f"同任务近 30 天 {len(prices)} 个在售样本的中位价 "
            f"{median_price:.2f} 元，当前价{'低' if (delta_pct or 0) < 0 else '高'} "
            f"{abs(delta_pct or 0):.1f}%"
        ),
    }


def _price_trend(container: Container, user_id: str, item: dict[str, Any], now: datetime) -> dict[str, Any]:
    history = container.repo.list_price_history(item["item_id"], days=30, user_id=user_id)
    points = [
        {
            "at": _iso_time(row.get("captured_at")),
            "price": _money(row.get("price")),
            "source": row.get("source") or "collect",
        }
        for row in history
        if _money(row.get("price")) is not None
    ]
    if not points:
        fallback_at = _iso_time(item.get("last_seen")) or now.isoformat(timespec="seconds")
        points = [{
            "at": fallback_at,
            "price": _money(item.get("price")),
            "source": "item",
        }]
    prices = [point["price"] for point in points if point["price"] is not None]
    first_price = prices[0] if prices else None
    last_price = prices[-1] if prices else None
    change_pct = (
        round((last_price - first_price) / first_price * 100.0, 1)
        if first_price and last_price is not None else None
    )
    return {
        "window_days": 30,
        "sample_size": len(points),
        "as_of": now.isoformat(timespec="seconds"),
        "points": points,
        "min_price": round(min(prices), 2) if prices else None,
        "max_price": round(max(prices), 2) if prices else None,
        "avg_price": round(sum(prices) / len(prices), 2) if prices else None,
        "latest_price": round(last_price, 2) if last_price is not None else None,
        "change_pct": change_pct,
        "note": (
            f"近 30 天 {len(points)} 个快照，最低 {min(prices):.2f} 元、最高 {max(prices):.2f} 元"
            if prices else "尚无价格快照"
        ),
    }


def _seller_factors(item: dict[str, Any], seller: dict[str, Any]) -> dict[str, list[str]]:
    """汇总卖家四维评分依据；价格维度附带目标价偏离度。"""
    current = _money(item.get("price"))
    target = _money(item.get("max_price"))
    factors: dict[str, list[str]] = {
        "professional": [
            f"在售 {seller.get('on_sale_count') or 0} 件",
            f"30 天发布 {seller.get('post_count_30d') or 0} 条",
            f"已售 {seller.get('sold_count') or 0} 件",
        ],
        "credit": [
            f"信用分 {seller.get('credit_score') if seller.get('credit_score') is not None else '未知'}",
            f"注册 {seller.get('register_days') or 0} 天",
        ],
        "dispute": [
            f"差评 {seller.get('bad_review_count') or 0} 条",
            f"黑名单 {'是' if seller.get('in_blacklist') else '否'}",
        ],
        "price": [
            f"当前价 {current:.2f} 元" if current is not None else "当前价未知",
            f"目标价 {target:.2f} 元" if target is not None else "未设目标价",
        ],
    }
    if current is not None and target is not None and target > 0:
        gap = (current - target) / target * 100.0
        direction = "低于" if gap < 0 else "高于"
        factors["price"].append(f"{direction}目标价 {abs(gap):.1f}%")
    return factors


def _seller_dimensions(item: dict[str, Any], seller: dict[str, Any] | None, scores: dict[str, int]) -> list[dict[str, Any]]:
    factors = _seller_factors(item, seller or {})
    rows = []
    for key, label, weight in _DIMENSION_META:
        score = scores.get(key)
        rows.append({
            "key": key,
            "label": label,
            "score": int(score) if isinstance(score, (int, float)) else None,
            "weight": weight,
            "factors": factors[key],
            "available": score is not None,
        })
    return rows


_BATCH_ITEM_ACTION_MAP = {
    "observe": "observing",
    "ignore": "ignored",
    "dry_run": "dry_run",
    "approve": "approved",
}


def _check(
    key: str,
    label: str,
    passed: bool,
    detail: str,
    *,
    blocking: bool = True,
    warning: bool = False,
    fix: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造一条服务端检查结果。

    blocking=False 用于「需要人工确认但服务端没有档案」的项（如收货地址）：
    它不会阻断整批，但会以 warn 展示，避免把未校验说成已通过。
    warning=True 用于「校验通过但存在需要人工知晓的风险」的项（如职业卖家信号）。
    """
    if warning and passed:
        status = "warn"
    elif passed:
        status = "pass"
    elif blocking:
        status = "fail"
    else:
        status = "warn"
    return {
        "key": key,
        "label": label,
        "status": status,
        "detail": detail,
        "blocking": blocking,
        "fix": fix,
    }


_PRECHECK_FIXES: dict[str, dict[str, Any]] = {
    "login": {"label": "导入或刷新登录态", "route": "/accounts"},
    "consistency": {"label": "刷新机会队列并重新评估", "route": _ROUTE_OPPORTUNITIES},
    "price": {"label": "调整任务目标价/价格上限", "route": "/tasks"},
    "seller": {"label": "查看卖家画像与黑名单", "route": "/sellers"},
    "quota": {"label": "调整单日落单额度", "route": "/settings"},
    "duplicate": {"label": "查看关联订单记录", "route": "/orders"},
    "address": {"label": "在支付页确认收货地址/优惠", "route": None},
    "state": {"label": "查看决策轨迹", "route": _ROUTE_OPPORTUNITIES},
    "queue": {"label": "刷新机会队列", "route": _ROUTE_OPPORTUNITIES},
}


def _login_check(container: Container, user_id: str) -> dict[str, Any]:
    with container.repo.engine.connect() as conn:
        count = conn.execute(sa_text(
            "SELECT COUNT(1) FROM user_cookies WHERE user_id = :uid"
        ), {"uid": user_id}).scalar() or 0
    if count > 0:
        return _check("login", "登录态", True, f"当前账号存有 {int(count)} 条 Cookie",
                      fix=_PRECHECK_FIXES["login"])
    return _check("login", "登录态", False, "当前账号没有可用 Cookie，请重新登录后再批准",
                  fix=_PRECHECK_FIXES["login"])


def _consistency_check(container: Container, user_id: str, item_id: str) -> dict[str, Any]:
    """商品一致性：机会快照对应的 items 记录仍在售、标题/价格未漂移。"""
    with container.repo.engine.connect() as conn:
        live = conn.execute(sa_text(
            "SELECT title, price, is_sold FROM items WHERE id = :iid AND user_id = :uid"
        ), {"iid": item_id, "uid": user_id}).mappings().first()
    if live is None:
        return _check("consistency", _LABEL_CONSISTENCY, False, "商品记录已不存在，可能已被删除",
                      fix=_PRECHECK_FIXES["consistency"])
    if live["is_sold"]:
        return _check("consistency", _LABEL_CONSISTENCY, False, "商品已标记为售出",
                      fix=_PRECHECK_FIXES["consistency"])
    if not (live["title"] or "").strip():
        return _check("consistency", _LABEL_CONSISTENCY, False, "商品标题为空，快照不完整",
                      fix=_PRECHECK_FIXES["consistency"])
    if float(live["price"] or 0.0) <= 0:
        return _check("consistency", _LABEL_CONSISTENCY, False, "商品当前在售价无效（≤0）",
                      fix=_PRECHECK_FIXES["consistency"])
    return _check("consistency", _LABEL_CONSISTENCY, True,
                  f"商品仍在售：{live['title'][:30]}，当前在售价 {float(live['price']):.2f} 元",
                  fix=_PRECHECK_FIXES["consistency"])


_DEALER_ON_SALE_REDLINE = 10
_DEALER_POST_30D_REDLINE = 15
_DEALER_BAD_REVIEW_REDLINE = 3


def _seller_check(container: Container, seller_id: str | None) -> dict[str, Any]:
    """卖家红线：黑名单为阻断失败；职业卖家/差评信号为警告；无档案为需人工确认。"""
    if not seller_id:
        return _check("seller", "卖家红线", False, "商品未关联卖家档案，无法校验红线",
                      blocking=False, fix=_PRECHECK_FIXES["seller"])
    with container.repo.engine.connect() as conn:
        seller = conn.execute(sa_text(
            "SELECT nick, in_blacklist, on_sale_count, post_count_30d, bad_review_count"
            " FROM sellers WHERE id = :sid"
        ), {"sid": seller_id}).mappings().first()
    if seller is None:
        return _check("seller", "卖家红线", False, "本地无该卖家档案，红线未校验",
                      blocking=False, fix=_PRECHECK_FIXES["seller"])
    if seller["in_blacklist"]:
        return _check("seller", "卖家红线", False, "卖家在本地黑名单中，禁止执行",
                      fix=_PRECHECK_FIXES["seller"])
    signals: list[str] = []
    if int(seller["on_sale_count"] or 0) >= _DEALER_ON_SALE_REDLINE:
        signals.append(f"在售 {int(seller['on_sale_count'])} 件")
    if int(seller["post_count_30d"] or 0) >= _DEALER_POST_30D_REDLINE:
        signals.append(f"近 30 天发布 {int(seller['post_count_30d'])} 条")
    if int(seller["bad_review_count"] or 0) >= _DEALER_BAD_REVIEW_REDLINE:
        signals.append(f"差评 {int(seller['bad_review_count'])} 条")
    if signals:
        return _check("seller", "卖家红线", True,
                      "命中职业卖家/差评信号：" + "、".join(signals) + "；建议人工复核后再执行",
                      warning=True, fix=_PRECHECK_FIXES["seller"])
    return _check("seller", "卖家红线", True, "未见黑名单/职业卖家/差评红线信号",
                  fix=_PRECHECK_FIXES["seller"])


def _quota_check(container: Container, user_id: str, requested: int) -> dict[str, Any]:
    """单日真实落单额度检查；0 表示未配置上限（与 buyer.max_orders_per_day 同口径）。"""
    try:
        from xianyu_hunter.infra.yaml_config import get_config
        limit = int(get_config().buyer.max_orders_per_day)
    except Exception:  # noqa: BLE001 - 配置读取失败按“不限制”处理，与 Buyer 的默认一致
        limit = 0
    today_start = _utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    used = container.repo.count_real_orders_since(today_start, user_id=user_id)
    if limit <= 0:
        return _check("quota", "单日额度", True, f"未配置单日上限；今日已真实落单 {used} 次",
                      fix=_PRECHECK_FIXES["quota"])
    remaining = max(limit - used, 0)
    passed = remaining >= requested
    return _check(
        "quota", "单日额度", passed,
        f"上限 {limit} 单/UTC 日，今日已用 {used}，剩余 {remaining}，本批需要 {requested}",
        fix=_PRECHECK_FIXES["quota"],
    )


def _address_check(item: dict[str, Any]) -> dict[str, Any]:
    """地址检查：仓库没有收货地址档案，只能校验任务地区并明确标注人工确认。"""
    region = (item.get("task_region") or "").strip()
    if region:
        return _check(
            "address", "地址/优惠", True,
            f"任务地区「{region}」已配置；收货地址与优惠仍需在支付页人工确认",
            fix=_PRECHECK_FIXES["address"],
        )
    return _check(
        "address", "地址/优惠", False,
        "任务未配置地区，且系统没有收货地址/优惠档案；需在支付页人工确认",
        blocking=False, fix=_PRECHECK_FIXES["address"],
    )


def _batch_state_check(projected: dict[str, Any], action: str) -> dict[str, Any]:
    """按动作判断当前决策状态是否允许继续。"""
    status = projected["status"]
    label = projected["status_label"]
    if action == "approve":
        allowed = status in ("pending", "observing")
        detail = f"当前状态「{label}」，批准只接受待决策/观察" if not allowed else f"当前状态「{label}」，可批准"
    elif action == "dry_run":
        allowed = status in ("pending", "observing", "needs_review")
        detail = f"当前状态「{label}」，可发起演练" if allowed else f"当前状态「{label}」，已结束决策窗口"
    else:
        allowed = status in ("pending", "observing", "needs_review")
        detail = f"当前状态「{label}」，可执行该操作" if allowed else f"当前状态「{label}」，已结束决策窗口"
    return _check("state", "决策状态", allowed, detail, fix=_PRECHECK_FIXES["state"])


def _batch_price_check(projected: dict[str, Any]) -> dict[str, Any]:
    """核对当前价仍不高于任务目标价。"""
    target = projected.get("target_price")
    price = projected.get("price")
    if target is None:
        return _check("price", "价格上限", False, "任务未配置目标价，无法确认当前价仍达标",
                      fix=_PRECHECK_FIXES["price"])
    return _check(
        "price", "价格上限", float(price) <= float(target),
        f"当前价 {price:.2f} 元，目标价 {target:.2f} 元",
        fix=_PRECHECK_FIXES["price"],
    )


def _batch_duplicate_check(projected: dict[str, Any], decision: dict[str, Any] | None) -> dict[str, Any]:
    """防止对已有真实订单或已批准记录重复批准。"""
    if projected.get("has_active_order"):
        return _check("duplicate", "重复下单", False,
                      "已有真实订单进入执行链，禁止重复批准", fix=_PRECHECK_FIXES["duplicate"])
    if decision and decision.get("action") == "approved":
        return _check("duplicate", "重复下单", False,
                      "已有批准记录，正在等待执行，禁止重复批准", fix=_PRECHECK_FIXES["duplicate"])
    return _check("duplicate", "重复下单", True, "无重复真实订单/批准记录",
                  fix=_PRECHECK_FIXES["duplicate"])


def _batch_item_checks(
    container: Container,
    user_id: str,
    action: str,
    item_id: str,
    row: dict[str, Any] | None,
    now: datetime,
    login: dict[str, Any],
    quota: dict[str, Any],
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    if row is None:
        checks.append(_check("queue", "机会队列", False, "商品不在当前机会队列或未完成低风险评估",
                             fix=_PRECHECK_FIXES["queue"]))
        return {
            "item_id": item_id,
            "title": "",
            "status_before": None,
            "status_label_before": None,
            "decision": None,
            "checks": checks,
            "passed": False,
            "warnings": [],
        }

    projected = _project(row, now)
    status = projected["status"]
    decision = projected.get("decision")
    checks.append(_check("queue", "机会队列", True, "最新评估为低风险，仍在机会队列",
                         fix=_PRECHECK_FIXES["queue"]))
    checks.append(_batch_state_check(projected, action))

    if action in ("dry_run", "approve"):
        checks.append(_consistency_check(container, user_id, projected["item_id"]))
        checks.append(_seller_check(container, row.get("seller_id")))
        checks.append(_batch_price_check(projected))
        checks.append(login)
        if action == "approve":
            checks.append(_batch_duplicate_check(projected, decision))
            checks.append(quota)
            checks.append(_address_check(row))

    failed = [c for c in checks if c["status"] == "fail"]
    return {
        "item_id": projected["item_id"],
        "title": projected["title"],
        "status_before": status,
        "status_label_before": projected["status_label"],
        "decision": decision,
        "checks": checks,
        "passed": not failed,
        "warnings": [c for c in checks if c["status"] == "warn"],
    }


def _decision_after(action: str, note: str | None, at: datetime) -> dict[str, Any]:
    labels = {
        "observe": _LABEL_OBSERVING,
        "ignore": "已忽略",
        "dry_run": "演练已登记",
        "approve": "已批准待执行",
    }
    return {
        "action": _BATCH_ITEM_ACTION_MAP[action],
        "label": labels[action],
        "note": note,
        "at": at.isoformat(timespec="seconds"),
    }


def _status_after(action: str, before: str) -> tuple[str, str]:
    if action == "observe":
        return "observing", _STATUS_LABELS["observing"]
    if action == "ignore":
        return "missed", _STATUS_LABELS["missed"]
    return before, _STATUS_LABELS.get(before, before)


def _upsert_opportunity_state(
    conn: Any,
    user_id: str,
    item_id: str,
    status: str,
    note: str | None,
    now: datetime,
) -> None:
    stmt = sqlite_insert(OpportunityStateRow).values(
        user_id=user_id, item_id=item_id, status=status,
        note=note, created_at=now, updated_at=now,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "item_id"],
        set_={"status": status, "note": note, "updated_at": now},
    )
    conn.execute(stmt)


def _insert_audit_rows(
    conn: Any,
    batch_id: str,
    user_id: str,
    action: str,
    note: str | None,
    request_id: str | None,
    status: str,
    items: list[dict[str, Any]],
    now: datetime,
) -> int:
    count = 0
    for item in items:
        checks = item.get("checks") or []
        item_id = item.get("item_id") or ""
        conn.execute(OpportunityActionRow.__table__.insert().values(
            id=uuid4().hex,
            batch_id=batch_id,
            user_id=user_id,
            item_id=item_id,
            action=action,
            status=status,
            checks_json=json.dumps(checks, ensure_ascii=False),
            note=note,
            request_id=request_id,
            created_at=now,
        ))
        count += 1
    return count


def _batch_response(
    *,
    batch_id: str,
    action: str,
    status: str,
    items: list[dict[str, Any]],
    applied_count: int,
    note: str | None,
    request_id: str | None,
    now: datetime,
    requires_confirmation: bool,
    message: str,
    audit_entries: int | None = None,
) -> dict[str, Any]:
    entries = applied_count if audit_entries is None else audit_entries
    return {
        "batch_id": batch_id,
        "action": action,
        "action_label": _BATCH_ACTION_LABELS[action],
        "status": status,
        "requires_confirmation": requires_confirmation,
        "requested": len(items),
        "succeeded": applied_count,
        "failed": len(items) - applied_count if status == "rejected" else 0,
        "applied_count": applied_count,
        "note": note,
        "request_id": request_id,
        "items": items,
        "audit": {
            "table": "opportunity_actions",
            "batch_id": batch_id,
            "entries": entries,
            "status": status,
        },
        "message": message,
        "generated_at": now.isoformat(timespec="seconds"),
    }


def _risk_block(item: dict[str, Any], seller: dict[str, Any] | None) -> dict[str, Any]:
    level = item.get("risk_level") or "unknown"
    reasons = item.get("reject_reasons") or []
    if isinstance(reasons, str):
        try:
            reasons = json.loads(reasons)
        except json.JSONDecodeError:
            reasons = [reasons]
    if not isinstance(reasons, list):
        reasons = [str(reasons)]
    if level == "low" and not reasons:
        reasons = ["四维评分与价格均达到机会阈值"]
    if seller and seller.get("in_blacklist"):
        level = "extreme" if level in ("low", "medium", "unknown") else level
        reasons = [*reasons, "卖家在本地黑名单中"]
    return {
        "level": level,
        "label": _RISK_LABELS.get(level, level),
        "reasons": reasons,
        "suggested_action": _RISK_ACTIONS.get(level, _RISK_ACTIONS["unknown"]),
    }


def _decision_trail(
    container: Container, user_id: str, item: dict[str, Any], now: datetime
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    first_seen = _iso_time(item.get("first_seen"))
    if first_seen:
        events.append({
            "at": first_seen,
            "type": "discovered",
            "title": "进入采集池",
            "detail": f"任务「{item.get('task_name') or '未关联任务'}」首次发现",
        })
    with container.repo.engine.connect() as conn:
        evals = conn.execute(
            select(EvaluationRow.id, EvaluationRow.score, EvaluationRow.risk_level, EvaluationRow.created_at)
            .where(EvaluationRow.user_id == user_id, EvaluationRow.item_id == item["item_id"])
            .order_by(EvaluationRow.created_at.desc(), EvaluationRow.id.desc())
            .limit(4)
        ).mappings().all()
    for ev in reversed(evals):
        events.append({
            "at": _iso_time(ev["created_at"]),
            "type": "evaluation",
            "title": f"评估 {int(ev['score'] or 0)} 分",
            "detail": f"风险等级：{_RISK_LABELS.get(ev['risk_level'], ev['risk_level'] or '未知')}",
        })
    if item.get("override_status"):
        override_label = _BATCH_DECISION_LABELS.get(
            item["override_status"],
            _STATUS_LABELS.get(item["override_status"], item["override_status"]),
        )
        events.append({
            "at": _iso_time(item.get("override_updated_at")) or first_seen,
            "type": "status",
            "title": f"人工标记：{override_label}",
            "detail": item.get("override_note") or "无备注",
        })
    with container.repo.engine.connect() as conn:
        orders = conn.execute(
            select(OrderRow.id, OrderRow.status, OrderRow.price, OrderRow.type, OrderRow.created_at)
            .where(OrderRow.user_id == user_id, OrderRow.item_id == item["item_id"])
            .order_by(OrderRow.created_at.desc())
            .limit(4)
        ).mappings().all()
    for order in reversed(orders):
        kind = "演练" if order["type"] == "dry_run" else "真实"
        events.append({
            "at": _iso_time(order["created_at"]),
            "type": "order",
            "title": f"{kind}订单 {_ORDER_STATUS_LABELS.get(order['status'], order['status'])}",
            "detail": f"成交价 {_money(order['price']) or 0:.2f} 元 · 订单 {order['id']}",
        })
    if item.get("is_sold"):
        events.append({
            "at": _iso_time(item.get("sold_detected_at")) or _iso_time(item.get("last_seen")) or now.isoformat(timespec="seconds"),
            "type": "sold",
            "title": "商品已售出",
            "detail": "后续不可再执行，仅保留复盘价值",
        })
    events.sort(key=lambda event: event["at"] or "")
    return events


def _similar_items(
    container: Container, user_id: str, item: dict[str, Any], now: datetime
) -> list[dict[str, Any]]:
    current = _money(item.get("price"))
    peers = [
        row for row in _query_rows(container, user_id)
        if row.get("task_id") == item.get("task_id") and row.get("item_id") != item.get("item_id")
    ]
    result = []
    for row in peers:
        projected = _project(row, now)
        peer_price = projected["price"]
        diff = round((peer_price - current) / current * 100.0, 1) if current else None
        result.append({
            "item_id": projected["item_id"],
            "title": projected["title"],
            "price": peer_price,
            "score": projected["score"],
            "status": projected["status"],
            "status_label": projected["status_label"],
            "thumb_url": projected.get("thumb_url"),
            "price_diff_pct": diff,
        })
    result.sort(key=lambda peer: abs(peer["price_diff_pct"] or 9999))
    return result[:6]


@router.get("/{item_id}/precheck")
def precheck_execution(
    item_id: str,
    request: Request,
    action: str = Query("approve", description="执行动作：approve=批准执行，dry_run=演练"),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """FR-10 执行前检查清单网关：服务端生成 7 项检查（含修复入口）。

    服务端为准：本端点只做只读预览；真正落库仍走 POST /batch，
    且 batch 内逐条重算同样检查，前端无法凭本地状态绕过。
    """
    if action not in ("approve", "dry_run"):
        raise HTTPException(status_code=422, detail="action 仅支持 approve/dry_run")
    user_id = _resolve_user_id(request)
    now = _utcnow().replace(tzinfo=None)
    rows = {row["item_id"]: row for row in _query_rows(container, user_id)}
    result = _batch_item_checks(
        container, user_id, action, item_id, rows.get(item_id),
        now, _login_check(container, user_id), _quota_check(container, user_id, 1),
    )
    return {
        "item_id": result["item_id"] or item_id,
        "action": action,
        "passed": result["passed"],
        "checklist": result["checks"],
        "warnings": result["warnings"],
        "generated_at": _iso_time(now),
    }


# ============== FR-11 演练 2.0：商品级演练 + 五步报告 ==============

_rehearsal_running: set[str] = set()
_rehearsal_bg_tasks: set[asyncio.Task] = set()


async def _run_rehearsal_execute(
    buyer: Any, item_id: str, cur: dict[str, Any], report_id: str,
    steps: list[dict[str, Any]],
) -> None:
    """执行演练的真实浏览器链路到确认页，并回填 execute 步骤结果。"""
    from xianyu_hunter.domain.order import BuyOutcome
    from xianyu_hunter.modules import rehearsal as _rehearsal

    stopped = False
    fail_reason = "浏览器未就绪，执行步未发起"
    timings: dict[str, Any] | None = None
    if buyer is not None:
        buyer._dry_run_artifact_dir = str(_rehearsal.artifact_dir(report_id))
        try:
            result = await buyer.buy(
                task_id=cur.get("task_id") or "",
                item_id=item_id,
                expected_price=float(cur.get("price") or 0.0),
                dry_run=True,
            )
            stopped = result.outcome == BuyOutcome.DRY_RUN_STOPPED
            timings = getattr(result, "dry_run_timings", None)
            if not stopped:
                fail_reason = result.error or f"演练未到达确认页（{result.outcome}）"
        except Exception as exc:  # noqa: BLE001
            fail_reason = f"演练执行异常: {exc}"
        finally:
            buyer._dry_run_artifact_dir = None
    _rehearsal.enrich_execute_step(
        steps, dry_run_timings=timings, stopped=stopped, fail_reason=fail_reason,
    )


async def _execute_item_rehearsal(
    container: Container, user_id: str, item_id: str,
    row: dict[str, Any], report_id: str, precheck: dict[str, Any],
) -> dict[str, Any]:
    """商品级演练 2.0：五步逐段计时，执行步走真实浏览器链路到确认页硬中止。

    采集/去重/评估/决策 四步由队列快照与服务端预检实时复算；
    执行步复用 Buyer 的 FR-C3-2 硬中止点（提交订单动作之前），并开启确认页脱敏截图。
    """
    from xianyu_hunter.modules import rehearsal as _rehearsal

    steps: list[dict[str, Any]] = []

    # 1. 采集：重新拉取商品快照（与队列同源口径）
    t0 = time.perf_counter()
    rows = {r["item_id"]: r for r in _query_rows(container, user_id)}
    cur = rows.get(item_id) or row
    steps.append(_rehearsal.make_step(
        "collect", "passed",
        duration_ms=int((time.perf_counter() - t0) * 1000),
        detail=f"商品快照：{cur.get('title') or item_id} ¥{cur.get('price')}",
    ))

    # 2. 去重：真实订单占用检查（演练自身不占幂等，可反复执行）
    t0 = time.perf_counter()
    existing = container.repo.find_order_by_task_item(cur.get("task_id") or "", item_id)
    dedup_detail = (
        f"该商品已有真实订单 {existing.get('order_no') or existing.get('id')}，"
        "演练不占幂等仍可执行" if existing else "无真实订单占用，可演练"
    )
    steps.append(_rehearsal.make_step(
        "dedup", "passed",
        duration_ms=int((time.perf_counter() - t0) * 1000),
        detail=dedup_detail,
    ))

    # 3. 评估：最新评分与风险快照
    steps.append(_rehearsal.make_step(
        "evaluate", "passed", duration_ms=0,
        detail=f"评估分 {cur.get('score')}，风险等级 {cur.get('risk_level') or '未知'}",
    ))

    # 4. 决策：FR-10 服务端预检清单（触发端已跑，未通过不会进入本函数）
    steps.append(_rehearsal.make_step(
        "decide", "passed", duration_ms=0,
        detail=f"预检 {len(precheck.get('checks') or [])} 项通过，决策=发起演练",
    ))

    # 5. 执行：浏览器链路到确认页，提交订单前硬中止（FR-C3-2 中止点）
    steps.append(_rehearsal.make_step("execute", "skipped", detail="未发起"))
    await _run_rehearsal_execute(getattr(container, "buyer", None), item_id, cur, report_id, steps)

    return _rehearsal.build_report(
        report_id=report_id, scope="item",
        task_id=cur.get("task_id"), item_id=item_id, steps=steps,
        extra={
            "warnings": len(precheck.get("warnings") or []),
            "artifact_dir": str(_rehearsal.get_data_dir() / "rehearsal" / report_id),
        },
    )


@router.post("/{item_id}/rehearsal")
async def trigger_item_rehearsal(
    item_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """演练 2.0（FR-11）：商品级演练，真实浏览器链路到确认页、确认支付前硬中止。

    与 batch dry_run 的「登记」不同，本端点实际启动链路并产出五步报告
    （采集→去重→评估→决策→执行，每步含耗时/失败原因与脱敏截图），
    诊断包经 GET /api/rehearsal/{report_id}/bundle 导出。
    演练全程不产生真实订单、不占单日额度、不触发交易。
    """
    from xianyu_hunter.modules import rehearsal as _rehearsal

    user_id = _resolve_user_id(request)
    now = _utcnow().replace(tzinfo=None)
    rows = {r["item_id"]: r for r in _query_rows(container, user_id)}
    row = rows.get(item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="机会不存在或不属于当前用户")
    if item_id in _rehearsal_running:
        raise HTTPException(status_code=409, detail="该商品已有演练正在执行，请稍候")
    precheck = _batch_item_checks(
        container, user_id, "dry_run", item_id, row,
        now, _login_check(container, user_id), _quota_check(container, user_id, 1),
    )
    if not precheck["passed"]:
        raise HTTPException(status_code=409, detail={
            "message": "执行前检查未通过，演练未发起",
            "checklist": precheck["checks"],
        })

    report_id = _rehearsal.new_report_id()
    _rehearsal_running.add(item_id)

    async def _run() -> None:
        try:
            report = await _execute_item_rehearsal(
                container, user_id, item_id, row, report_id, precheck,
            )
            _rehearsal.save_report(container.repo, report)
        except Exception:  # noqa: BLE001
            from xianyu_hunter.infra.logger import get_logger
            get_logger().exception("[Rehearsal] 商品级演练后台执行异常")
        finally:
            _rehearsal_running.discard(item_id)

    bg = asyncio.create_task(_run())
    _rehearsal_bg_tasks.add(bg)
    bg.add_done_callback(_rehearsal_bg_tasks.discard)
    return {
        "ok": True,
        "item_id": item_id,
        "report_id": report_id,
        "message": "演练 2.0 已触发：浏览器链路后台执行中，完成后经 /api/rehearsal 查看五步报告",
    }


@router.get("/{item_id}/detail")
def get_opportunity_detail(    item_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """机会详情聚合：一次返回价格、基准、卖家、风险、轨迹与同类样本。"""
    user_id = _resolve_user_id(request)
    with container.repo.engine.connect() as conn:
        row = conn.execute(sa_text(_DETAIL_SQL), {
            "uid": user_id,
            "item_id": item_id,
            **_ACTIVE_ORDER_PARAMS,
        }).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=_ERR_OPPORTUNITY_NOT_FOUND)
    item = dict(row)
    now = _utcnow().replace(tzinfo=None)
    seller = container.repo.get_seller(item["seller_id"]) if item.get("seller_id") else None
    if seller:
        seller = {
            key: value for key, value in seller.items()
            if key in {
                "id", "nick", "credit_score", "register_days", "on_sale_count", "sold_count",
                "post_count_30d", "bad_review_count", "in_blacklist", "last_visited",
            }
        }
        seller["last_visited"] = _iso_time(seller.get("last_visited"))
    risk = _risk_block(item, seller)
    projected = _project(item, now)
    if risk["level"] != "low" and projected["status"] in ("pending", "observing", "needs_review"):
        projected["status"] = "needs_review"
        projected["status_label"] = _STATUS_LABELS["needs_review"]
        projected["status_reason"] = f"最新评估为 {risk['label']}，未进入机会队列"
    dimension_scores = item.get("dimension_scores") or {}
    if isinstance(dimension_scores, str):
        try:
            dimension_scores = json.loads(dimension_scores)
        except json.JSONDecodeError:
            dimension_scores = {}
    if not isinstance(dimension_scores, dict):
        dimension_scores = {}
    images: list[str] = []
    try:
        parsed_images = json.loads(item.get("image_urls") or "[]")
        if isinstance(parsed_images, list):
            images = [str(url) for url in parsed_images if url]
    except (json.JSONDecodeError, TypeError):
        images = []
    return {
        **projected,
        "description": item.get("description") or "",
        "seller_id": item.get("seller_id"),
        "images": images,
        "seller": seller,
        "seller_dimensions": _seller_dimensions(item, seller, dimension_scores),
        "price_trend": _price_trend(container, user_id, item, now),
        "benchmark": _price_benchmark(container, user_id, item, now),
        "risk": risk,
        "decision_trail": _decision_trail(container, user_id, item, now),
        "similar": _similar_items(container, user_id, item, now),
        "generated_at": now.isoformat(timespec="seconds"),
    }


def _legacy_queue_page(
    container: Container, user_id: str, *, status: str | None, task_id: str | None,
    q: str | None, sort: str, order: str, limit: int, offset: int, now: datetime,
) -> tuple[list[dict[str, Any]], dict[str, int], int]:
    """全量投影路径：筛选、计数、排序与分页，小库下与旧口径逐字段一致。"""
    all_items = [_project(row, now) for row in _query_rows(container, user_id)]
    if task_id:
        all_items = [item for item in all_items if item["task_id"] == task_id]
    if q:
        needle = q.casefold()
        all_items = [item for item in all_items if needle in item["title"].casefold()]
    counts = _counts(all_items)
    if status:
        all_items = [item for item in all_items if item["status"] == status]
    page = _sort_items(all_items, sort, order)[offset:offset + limit]
    return page, counts, len(all_items)


@router.get("")
def list_opportunities(
    request: Request,
    container: Container = Depends(get_container),
    status: str | None = Query(default=None, description="待决策/观察/需核验/已执行/已错过"),
    task_id: str | None = Query(default=None),
    q: str | None = Query(default=None, max_length=100),
    sort: str = Query(default="score"),
    order: Literal["asc", "desc"] = Query(default="desc"),
    view_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    """统一机会队列：一次请求完成筛选、排序、分页与状态计数。"""
    user_id = _resolve_user_id(request)
    if status and status not in _ALLOWED_STATUS:
        raise HTTPException(status_code=400, detail=f"未知状态：{status}")
    if sort not in _ALLOWED_SORTS:
        raise HTTPException(status_code=400, detail=f"未知排序：{sort}")

    if view_id:
        filters = _get_view(container, user_id, view_id)["filters"]
        status = filters.get("status")
        task_id = filters.get("task_id")
        q = filters.get("q")
        sort = filters.get("sort", sort)
        if sort not in _ALLOWED_SORTS:
            sort = "score"
        saved_order = filters.get("order")
        if saved_order in ("asc", "desc"):
            order = saved_order

    now = _utcnow().replace(tzinfo=None)
    order_clause = _queue_order_clause(sort, order)
    counts: dict[str, int] | None = None
    page: list[dict[str, Any]] | None = None
    total = 0

    if order_clause:
        # 先做一次轻量状态聚合：候选量 ≤1000 时沿用旧的全量投影路径，确保
        # 既有小库排序/计数逐字段不变；超过阈值才启用 SQL LIMIT/OFFSET。
        db_counts = _queue_scope_counts(
            container, user_id, task_id=task_id, q=q, now=now,
        )
        if sum(db_counts.values()) > _QUEUE_PUSHDOWN_THRESHOLD:
            rows = _query_queue_page(
                container, user_id, status=status, task_id=task_id, q=q, now=now,
                order_clause=order_clause, limit=limit, offset=offset,
            )
            page = [_project(row, now) for row in rows]
            counts = db_counts
            total = sum(counts.values()) if not status else counts.get(status, 0)
    if page is None:
        page, counts, total = _legacy_queue_page(
            container, user_id, status=status, task_id=task_id, q=q,
            sort=sort, order=order, limit=limit, offset=offset, now=now,
        )

    return {
        "items": page,
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts": counts,
        "filters": {"status": status, "task_id": task_id, "q": q, "sort": sort, "order": order},
        "sort": {
            "key": sort,
            "label": _SORT_LABELS[sort],
            "order": order,
            "formula": "rank_score = max(任务目标价 - 当前价, 0) × (评分/100) × (1/(1+首见天数/7))",
            "explain": "每条机会的 sort_factors 给出三个因子与最终 rank_score，可逐项核对",
        },
        "views": _views(container, user_id),
        "generated_at": _utcnow().isoformat(timespec="seconds"),
    }


def _apply_batch_writes(
    container: Container, user_id: str, action: str, note: str | None,
    batch_id: str, request_id: str | None, items: list[dict[str, Any]],
    rows: dict[str, dict[str, Any]], now: datetime,
) -> int:
    """在单事务内写入机会状态、演练登记与审计行，返回审计条数。"""
    state_status = _BATCH_ITEM_ACTION_MAP[action]
    with container.repo.engine.begin() as conn:
        for item in items:
            _upsert_opportunity_state(
                conn, user_id, item["item_id"], state_status, note, now,
            )
            if action == "dry_run":
                row = rows[item["item_id"]]
                conn.execute(OrderRow.__table__.insert().values(
                    id=uuid4().hex,
                    task_id=row.get("task_id"),
                    item_id=item["item_id"],
                    seller_id=row.get("seller_id"),
                    order_no=None,
                    price=float(row.get("price") or 0.0),
                    status=OrderStatus.DRY_RUN.value,
                    type="dry_run",
                    screenshot=None,
                    error="批量演练登记：未启动真实浏览器链路，不产生真实订单",
                    confirmed_at=None,
                    paid_at=None,
                    created_at=now,
                    user_id=user_id,
                ))
        return _insert_audit_rows(
            conn, batch_id, user_id, action, note, request_id, "applied", items, now,
        )


def _mark_items_after(
    items: list[dict[str, Any]], action: str, note: str | None, now: datetime,
) -> None:
    """回填每条机会在本次批量动作后的状态与决策展示字段。"""
    for item in items:
        before = item.get("status_before") or "pending"
        after, after_label = _status_after(action, before)
        item["status_after"] = after
        item["status_label_after"] = after_label
        item["decision_after"] = _decision_after(action, note, now)


def _batch_applied_message(action: str, count: int) -> str:
    if action == "dry_run":
        return f"已登记 {count} 条演练记录（不产生真实订单；完整浏览器链路由演练 2.0 承接）"
    if action == "approve":
        return f"已批准 {count} 条机会，已进入执行队列等待执行"
    return f"已批量{_BATCH_ACTION_LABELS[action]} {count} 条机会"


@router.post("/batch")
def batch_decide(
    payload: OpportunityBatchRequest,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """批量决策：原子校验 + 原子写入 + 逐条审计。

    安全边界：
    - approve 是危险动作，confirm=false 时只返回服务端检查结果，不落库；
    - 任一 item 的 blocking 检查失败，整批不执行（不会出现部分成功）；
    - 检查与写入之间不重新读取商品，避免同一请求内口径漂移；写入在同一事务内完成。
    """
    user_id = _resolve_user_id(request)
    item_ids: list[str] = []
    for raw in payload.item_ids:
        value = raw.strip()
        if value and value not in item_ids:
            item_ids.append(value)
    if not item_ids:
        raise HTTPException(status_code=400, detail="item_ids 不能为空")
    if len(item_ids) > _BATCH_MAX_ITEMS:
        raise HTTPException(status_code=400, detail=f"单批最多 {_BATCH_MAX_ITEMS} 条机会")

    now = _utcnow().replace(tzinfo=None)
    batch_id = uuid4().hex
    rows = {row["item_id"]: row for row in _query_rows(container, user_id)}
    login = _login_check(container, user_id)
    quota = _quota_check(container, user_id, len(item_ids))
    items = [
        _batch_item_checks(
            container, user_id,
            payload.action, item_id, rows.get(item_id),
            now, login, quota,
        )
        for item_id in item_ids
    ]
    all_passed = all(item["passed"] for item in items)

    if not all_passed:
        failed_count = sum(1 for item in items if not item["passed"])
        with container.repo.engine.begin() as conn:
            audit_entries = _insert_audit_rows(
                conn, batch_id, user_id, payload.action, payload.note,
                payload.request_id, "rejected", items, now,
            )
        return _batch_response(
            batch_id=batch_id,
            action=payload.action,
            status="rejected",
            items=items,
            applied_count=0,
            note=payload.note,
            request_id=payload.request_id,
            now=now,
            requires_confirmation=False,
            message=f"{failed_count} 条机会检查未通过，整批未执行；逐条原因见 items[].checks",
            audit_entries=audit_entries,
        )

    if payload.action == "approve" and not payload.confirm:
        return _batch_response(
            batch_id=batch_id,
            action=payload.action,
            status="confirmation_required",
            items=items,
            applied_count=0,
            note=payload.note,
            request_id=payload.request_id,
            now=now,
            requires_confirmation=True,
            message=(
                f"已完成 {len(items)} 条服务端检查；批准属于危险动作，"
                "请确认检查清单后再次提交"
            ),
            audit_entries=0,
        )

    audit_entries = _apply_batch_writes(
        container, user_id, payload.action, payload.note,
        batch_id, payload.request_id, items, rows, now,
    )
    _mark_items_after(items, payload.action, payload.note, now)
    message = _batch_applied_message(payload.action, len(items))
    return _batch_response(
        batch_id=batch_id,
        action=payload.action,
        status="applied",
        items=items,
        applied_count=len(items),
        note=payload.note,
        request_id=payload.request_id,
        now=now,
        requires_confirmation=False,
        message=message,
        audit_entries=audit_entries,
    )


@router.patch("/{item_id}/status")
def update_status(
    item_id: str,
    request: Request,
    payload: OpportunityStatusUpdate = Body(...),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """人工状态变更：pending 清除覆盖，observing 写入覆盖；其余状态由投影实时推导。"""
    user_id = _resolve_user_id(request)
    with container.repo.engine.connect() as conn:
        exists = conn.execute(sa_text(
            "SELECT 1 FROM items WHERE id = :item_id AND user_id = :uid LIMIT 1"
        ), {"item_id": item_id, "uid": user_id}).scalar()
    if not exists:
        raise HTTPException(status_code=404, detail="商品不存在或不属于当前用户")

    if payload.status == "pending":
        with container.repo.engine.begin() as conn:
            conn.execute(delete(OpportunityStateRow).where(
                OpportunityStateRow.user_id == user_id,
                OpportunityStateRow.item_id == item_id,
            ))
    else:
        now = _utcnow()
        with container.repo.engine.begin() as conn:
            stmt = sqlite_insert(OpportunityStateRow).values(
                user_id=user_id, item_id=item_id, status="observing",
                note=payload.note, created_at=now, updated_at=now,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["user_id", "item_id"],
                set_={"status": "observing", "note": payload.note, "updated_at": now},
            )
            conn.execute(stmt)
    return {"item_id": item_id, "status": payload.status, "status_label": _STATUS_LABELS[payload.status]}


@router.get("/views")
def list_views(
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    return {"views": _views(container, _resolve_user_id(request))}


@router.post("/views")
def save_view(
    payload: OpportunityViewCreate,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """保存当前筛选/排序；同名视图覆盖，不产生重复条目。"""
    user_id = _resolve_user_id(request)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="视图名不能为空")
    filters_json = json.dumps(payload.filters or {}, ensure_ascii=False, sort_keys=True)
    now = _utcnow()
    with container.repo.engine.begin() as conn:
        existing = conn.execute(
            select(OpportunityViewRow.id).where(
                OpportunityViewRow.user_id == user_id,
                OpportunityViewRow.name == name,
            )
        ).scalar_one_or_none()
        if existing:
            view_id = existing
            conn.execute(
                OpportunityViewRow.__table__.update()
                .where(OpportunityViewRow.id == view_id)
                .values(filters_json=filters_json, updated_at=now)
            )
        else:
            view_id = uuid4().hex
            conn.execute(OpportunityViewRow.__table__.insert().values(
                id=view_id, user_id=user_id, name=name,
                filters_json=filters_json, created_at=now, updated_at=now,
            ))
    return {"id": view_id, "name": name, "filters": payload.filters or {}, "updated_at": now}


@router.delete("/views/{view_id}")
def delete_view(
    view_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    user_id = _resolve_user_id(request)
    with container.repo.engine.begin() as conn:
        result = conn.execute(delete(OpportunityViewRow).where(
            OpportunityViewRow.id == view_id,
            OpportunityViewRow.user_id == user_id,
        ))
    if result.rowcount == 0:
        raise HTTPException(status_code=404, detail="视图不存在")
    return {"deleted": True, "id": view_id}


# ============== FR-29 决策解释与反事实推导（T06797） ==============

_SELLER_PROFILE_KEYS = (
    "id", "nick", "credit_score", "register_days", "on_sale_count",
    "sold_count", "top_category", "top_category_ratio", "post_count_30d",
    "bad_review_count", "in_blacklist",
)


class CounterfactualRequest(BaseModel):
    """反事实假设：只接受可验证的结构化字段，不接受自由文本市场判断。"""
    price: float | None = Field(default=None, gt=0, le=10_000_000)
    seller_on_sale_count: int | None = Field(default=None, ge=0, le=100_000)


def _rebuild_eval_inputs(container: Container, item: dict[str, Any]):
    """从机会行 + 卖家画像重建 Evaluator 输入（当前数据快照）。"""
    detail = ItemDetail(
        id=str(item.get("item_id") or ""),
        title=str(item.get("title") or ""),
        price=float(item.get("price") or 0.0),
        region=str(item.get("region") or ""),
        seller_id=str(item.get("seller_id") or ""),
        want_cnt=int(item.get("want_cnt") or 0),
        view_cnt=int(item.get("view_cnt") or 0),
        description=str(item.get("description") or ""),
    )
    seller = None
    raw_seller = container.repo.get_seller(detail.seller_id) if detail.seller_id else None
    if raw_seller:
        kwargs = {k: raw_seller[k] for k in _SELLER_PROFILE_KEYS if k in raw_seller}
        kwargs.setdefault("id", detail.seller_id)
        seller = SellerProfile(**kwargs)
    price_range = None
    if item.get("max_price") is not None:
        price_range = PriceRange(max_price=float(item["max_price"]))
    return detail, seller, price_range


@router.get("/{item_id}/explain")
def explain_opportunity_decision(
    item_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """解释"为什么推荐/为什么不推荐"：结论与因子均追溯到评估保存值。"""
    user_id = _resolve_user_id(request)
    with container.repo.engine.connect() as conn:
        row = conn.execute(sa_text(_DETAIL_SQL), {
            "uid": user_id, "item_id": item_id, **_ACTIVE_ORDER_PARAMS,
        }).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=_ERR_OPPORTUNITY_NOT_FOUND)
    item = dict(row)
    dimension_scores = item.get("dimension_scores") or {}
    if isinstance(dimension_scores, str):
        try:
            dimension_scores = json.loads(dimension_scores)
        except json.JSONDecodeError:
            dimension_scores = {}
    reject_reasons = item.get("reject_reasons") or []
    if isinstance(reject_reasons, str):
        try:
            reject_reasons = json.loads(reject_reasons)
        except json.JSONDecodeError:
            reject_reasons = [reject_reasons]
    from xianyu_hunter.infra.yaml_config import get_config
    cfg = get_config().eval
    weights = {
        "professional": cfg.weights.professional,
        "credit": cfg.weights.credit,
        "dispute": cfg.weights.dispute,
        "price": cfg.weights.price,
    }
    explanation = explain_decision(
        saved_score=int(item.get("score") or 0),
        saved_risk_level=str(item.get("risk_level") or "unknown"),
        dimension_scores=dimension_scores,
        reject_reasons=[str(r) for r in reject_reasons],
        weights=weights,
        price=float(item.get("price") or 0.0),
        target_max_price=float(item["max_price"]) if item.get("max_price") is not None else None,
    )
    return {
        "item_id": item_id,
        "explanation": explanation,
        "counterfactual_guide": {
            "supported_fields": ["price", "seller_on_sale_count"],
            "usage": "POST /api/opportunities/{item_id}/counterfactual "
                     '{"price": 800} 或 {"seller_on_sale_count": 5}',
            "disclaimer": DISCLAIMER,
        },
    }


@router.post("/{item_id}/counterfactual")
def counterfactual_opportunity(
    item_id: str,
    request: Request,
    payload: CounterfactualRequest = Body(...),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """反事实推导：如果价格降到 X / 卖家在售降到 Y，评分与门槛会怎么变。"""
    user_id = _resolve_user_id(request)
    with container.repo.engine.connect() as conn:
        row = conn.execute(sa_text(_DETAIL_SQL), {
            "uid": user_id, "item_id": item_id, **_ACTIVE_ORDER_PARAMS,
        }).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail=_ERR_OPPORTUNITY_NOT_FOUND)
    item = dict(row)
    what_if = {k: v for k, v in payload.model_dump().items() if v is not None}
    if not what_if:
        raise HTTPException(status_code=400, detail="至少给出一个反事实字段：price / seller_on_sale_count")
    detail, seller, price_range = _rebuild_eval_inputs(container, item)
    result = counterfactual(
        Evaluator(), detail, seller, what_if,
        price_range=price_range,
        saved_score=int(item.get("score") or 0),
    )
    return {"item_id": item_id, **result}
