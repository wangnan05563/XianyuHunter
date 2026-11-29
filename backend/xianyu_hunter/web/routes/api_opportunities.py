"""统一机会队列 API（FR-02）

端点：
- GET    /api/opportunities                 机会队列（筛选/排序/分页/保存视图）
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
from datetime import datetime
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
        SELECT e.item_id, e.score, e.risk_level, e.created_at AS evaluated_at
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
