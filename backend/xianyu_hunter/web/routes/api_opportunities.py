"""统一机会队列 API（FR-02）

端点：
- GET    /api/opportunities                 机会队列（筛选/排序/分页/保存视图）
- GET    /api/opportunities/{item_id}/detail 机会详情（价格/基准/卖家/风险/轨迹/同类）
- PATCH  /api/opportunities/{item_id}/status 人工状态（待决策/观察）
- GET    /api/opportunities/views            保存视图列表
- POST   /api/opportunities/views            保存/覆盖视图
- DELETE /api/opportunities/views/{view_id}  删除视图

投影口径：
- 机会来自「评估通过」的商品：取每个商品最新一条评估，只保留 risk_level='low'；
- 同一商品永远只出一行（latest CTE 按 item_id 去重）；
- 状态优先级：真实执行中/成功订单 > 已售/超过 30 天 > 人工观察 > 评分/目标价不达标 > 待决策。

排序可解释：
- expected_saving = max(任务最高可接受价 - 当前价, 0)
- confidence = 最新评分 / 100
- freshness = 1 / (1 + 首见天数 / 7)（最低 0.05）
- rank_score = expected_saving * confidence * freshness
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy import text as sa_text

from xianyu_hunter.container import Container
from xianyu_hunter.domain.order import OrderStatus
from xianyu_hunter.infra.db_models import (
    EvaluationRow,
    OrderRow,
    OpportunityStateRow,
    OpportunityViewRow,
    _utcnow,
)
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/opportunities", tags=["opportunities"])

_STATUS_LABELS = {
    "pending": "待决策",
    "observing": "观察",
    "needs_review": "需核验",
    "executed": "已执行",
    "missed": "已错过",
}
_ALLOWED_SORTS = {"score", "saving", "freshness", "confidence", "price_asc", "first_seen"}
_ALLOWED_STATUS = {"pending", "observing", "needs_review", "executed", "missed"}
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


def _resolve_user_id(request: Request) -> str:
    return getattr(request.state, "user_id", None) or "default"


def _latest_eval_sql() -> str:
    return """
        SELECT e.item_id, e.score, e.risk_level, e.created_at AS evaluated_at,
               e.dimension_scores, e.reject_reasons
        FROM evaluations e
        WHERE e.user_id = :uid
          AND e.id = (
              SELECT e2.id FROM evaluations e2
              WHERE e2.item_id = e.item_id AND e2.user_id = :uid
              ORDER BY e2.created_at DESC, e2.id DESC
              LIMIT 1
          )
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
        t.name AS task_name,
        t.max_price,
        l.score,
        l.risk_level,
        l.evaluated_at,
        s.status AS override_status,
        s.note AS override_note,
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

    if row.get("has_active_order"):
        status, reason = "executed", "已有真实订单进入执行链"
    elif row.get("is_sold"):
        status, reason = "missed", "商品已售出，错过决策窗口"
    elif age_days > _MISSED_AFTER_DAYS:
        status, reason = "missed", f"首见已超过 {_MISSED_AFTER_DAYS} 天未决策"
    elif row.get("override_status") == "observing":
        status, reason = "observing", "已加入观察"
    elif score < _REVIEW_SCORE_THRESHOLD:
        status, reason = "needs_review", f"评分 {score} 低于 {_REVIEW_SCORE_THRESHOLD}"
    elif max_price is None:
        status, reason = "needs_review", "任务未配置目标价，无法计算可省金额"
    elif price > max_price:
        status, reason = "needs_review", "当前价高于任务目标价"
    else:
        status, reason = "pending", "评分与价格均达标"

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
        "override_note": row.get("override_note"),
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
    counts = {key: 0 for key in _STATUS_LABELS}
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


def _seller_dimensions(item: dict[str, Any], seller: dict[str, Any] | None, scores: dict[str, int]) -> list[dict[str, Any]]:
    seller = seller or {}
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
        factors["price"].append(f"{'低于' if gap < 0 else '高于'}目标价 {abs(gap):.1f}%")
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
        events.append({
            "at": _iso_time(item.get("override_updated_at")) or first_seen,
            "type": "status",
            "title": f"人工标记：{_STATUS_LABELS.get(item['override_status'], item['override_status'])}",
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


@router.get("/{item_id}/detail")
def get_opportunity_detail(
    item_id: str,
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
        raise HTTPException(status_code=404, detail="机会不存在或尚未完成评估")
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
        saved = _get_view(container, user_id, view_id)
        filters = saved["filters"]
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
    items = [_project(row, now) for row in _query_rows(container, user_id)]
    if task_id:
        items = [item for item in items if item["task_id"] == task_id]
    if q:
        needle = q.casefold()
        items = [item for item in items if needle in item["title"].casefold()]
    counts = _counts(items)
    if status:
        items = [item for item in items if item["status"] == status]
    total = len(items)
    items = _sort_items(items, sort, order)
    page = items[offset:offset + limit]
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
