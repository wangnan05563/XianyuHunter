"""总览「今日简报」聚合 API（FR-01）

端点：
- GET /api/briefing/today       今日简报 JSON（总览首屏一次请求拿全 5 个数字 + 建议优先处理）
- GET /api/briefing/today.md    今日简报 Markdown 下载（「支持导出简报」的接口层）

口径（与 stats_today 的 UTC 日界保持一致，避免两套「今日」）：
- 新增机会：`first_seen >= 今日 00:00 UTC` 且最新评估为 low、未售出的商品；
- 待决策：最新评估为 low、未售出、且没有真实执行中的订单；跨天累计，不只看今天；
- 已执行：今日 `type='real'` 且 `status='succeeded'` 的订单，按商品去重；
- 风险拦截：今日最新评估为 high 的商品，按商品去重（同日重评覆盖旧结论）；
- 预计可省：待决策商品的 `任务最高可接受价 - 当前价` 求和，只统计有 max_price 且价格更低的样本。

设计约束：
- 数据全部来自本机 SQLite，不调用外部服务；
- 只返回聚合数字 + 最多 3 条推荐，避免首屏响应体过大；
- 空数据返回明确 `empty_state`，不返回空白表格；
- 全部查询按 `user_id` 隔离，多用户部署下不串数据。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import text as sa_text

from xianyu_hunter.container import Container
from xianyu_hunter.domain.order import OrderStatus
from xianyu_hunter.infra.db_models import _utcnow
from xianyu_hunter.web.cache import cached_ttl
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api", tags=["briefing"])

# 推荐区最多展示条数：总览首屏保持 3 秒可读完，完整队列留给机会中心
_RECOMMEND_LIMIT = 3

# 真实执行中/已完成的订单状态：这些商品不再算「待决策」。
# 失败/取消/演练可以重新决策，故排除在外。这里用显式命名参数而不是 tuple 展开，
# 因为 text() 的 IN 绑定在不同 SQLAlchemy 版本对元组展开行为不一致。
_ORDER_DECIDED_PARAMS = {
    "pending_pay": OrderStatus.PENDING_PAY.value,
    "takeover_pending": OrderStatus.TAKEOVER_PENDING.value,
    "succeeded": OrderStatus.SUCCEEDED.value,
}


def _money(value: float) -> str:
    """人民币展示：千分位 + 两位小数，避免首页出现 1234.5 这类不齐整数字。"""
    return f"¥{value:,.2f}"


def _resolve_user_id(request: Request) -> str:
    """取请求用户；鉴权关闭的单机模式 middleware 会写 default，这里再兜一层。"""
    return getattr(request.state, "user_id", None) or "default"


def _latest_evaluation_sql() -> str:
    """每个商品最新一条评估的 CTE。

    为什么用相关子查询而非窗口函数：evaluations 已有 item_id 索引，单商品最新一条
    是索引内 ORDER BY LIMIT 1，数据量大时比全表 ROW_NUMBER 更省；SQLite 也无需
    为了窗口函数把整个用户评估集物化一次。
    """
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


_OPPORTUNITIES_SQL = f"""
    WITH latest AS ({_latest_evaluation_sql()}),
    opps AS (
        SELECT
            i.id,
            i.title,
            i.price,
            i.first_seen,
            i.task_id,
            t.name AS task_name,
            t.max_price,
            l.score,
            CASE
                WHEN t.max_price IS NOT NULL AND t.max_price > i.price
                THEN t.max_price - i.price
                ELSE 0
            END AS saving,
            CASE WHEN EXISTS (
                SELECT 1 FROM orders o
                WHERE o.item_id = i.id
                  AND o.user_id = :uid
                  AND o.type = 'real'
                  AND o.status IN (:pending_pay, :takeover_pending, :succeeded)
            ) THEN 1 ELSE 0 END AS has_order
        FROM items i
        JOIN latest l ON l.item_id = i.id
        LEFT JOIN tasks t ON t.id = i.task_id AND t.user_id = :uid
        WHERE i.user_id = :uid
          AND i.is_sold = 0
          AND l.risk_level = 'low'
    )
    SELECT
        SUM(CASE WHEN first_seen >= :today_start THEN 1 ELSE 0 END) AS new_opportunities,
        SUM(CASE WHEN has_order = 0 THEN 1 ELSE 0 END) AS pending_decisions,
        SUM(CASE WHEN has_order = 0 THEN saving ELSE 0 END) AS estimated_savings,
        SUM(CASE WHEN has_order = 0 AND saving > 0 THEN 1 ELSE 0 END) AS savings_samples
    FROM opps
"""

_RECOMMENDED_SQL = f"""
    WITH latest AS ({_latest_evaluation_sql()}),
    opps AS (
        SELECT
            i.id,
            i.title,
            i.price,
            i.first_seen,
            t.name AS task_name,
            t.max_price,
            l.score,
            CASE
                WHEN t.max_price IS NOT NULL AND t.max_price > i.price
                THEN t.max_price - i.price
                ELSE 0
            END AS saving,
            CASE WHEN EXISTS (
                SELECT 1 FROM orders o
                WHERE o.item_id = i.id
                  AND o.user_id = :uid
                  AND o.type = 'real'
                  AND o.status IN (:pending_pay, :takeover_pending, :succeeded)
            ) THEN 1 ELSE 0 END AS has_order
        FROM items i
        JOIN latest l ON l.item_id = i.id
        LEFT JOIN tasks t ON t.id = i.task_id AND t.user_id = :uid
        WHERE i.user_id = :uid
          AND i.is_sold = 0
          AND l.risk_level = 'low'
    )
    SELECT id, title, price, task_name, max_price, saving, score
    FROM opps
    WHERE has_order = 0 AND saving > 0
    ORDER BY saving DESC, first_seen DESC
    LIMIT {_RECOMMEND_LIMIT}
"""

_RISK_SQL = f"""
    WITH latest AS ({_latest_evaluation_sql()})
    SELECT COUNT(*) AS cnt
    FROM latest
    WHERE risk_level = 'high' AND evaluated_at >= :today_start
"""

_EXECUTED_SQL = """
    SELECT COUNT(DISTINCT item_id) AS cnt
    FROM orders
    WHERE user_id = :uid
      AND type = 'real'
      AND status = :succeeded
      AND created_at >= :today_start
"""


def _query_opportunities(engine, user_id: str, today_start: datetime) -> dict[str, Any]:
    with engine.connect() as conn:
        row = conn.execute(sa_text(_OPPORTUNITIES_SQL), {
            "uid": user_id,
            "today_start": today_start,
            **_ORDER_DECIDED_PARAMS,
        }).mappings().one()
    return {
        "new_opportunities": int(row["new_opportunities"] or 0),
        "pending_decisions": int(row["pending_decisions"] or 0),
        "estimated_savings": round(float(row["estimated_savings"] or 0.0), 2),
        "savings_samples": int(row["savings_samples"] or 0),
    }


def _query_recommended(engine, user_id: str) -> list[dict[str, Any]]:
    with engine.connect() as conn:
        rows = conn.execute(sa_text(_RECOMMENDED_SQL), {
            "uid": user_id,
            **_ORDER_DECIDED_PARAMS,
        }).mappings().all()
    items: list[dict[str, Any]] = []
    for r in rows:
        items.append({
            "item_id": r["id"],
            "title": r["title"],
            "price": round(float(r["price"] or 0.0), 2),
            "task_name": r["task_name"] or "未关联任务",
            "target_price": round(float(r["max_price"]), 2) if r["max_price"] is not None else None,
            "estimated_saving": round(float(r["saving"] or 0.0), 2),
            "score": int(r["score"] or 0),
        })
    return items


def _query_risk_blocked(engine, user_id: str, today_start: datetime) -> int:
    with engine.connect() as conn:
        return int(conn.execute(sa_text(_RISK_SQL), {
            "uid": user_id,
            "today_start": today_start,
        }).scalar() or 0)


def _query_executed(engine, user_id: str, today_start: datetime) -> int:
    with engine.connect() as conn:
        return int(conn.execute(sa_text(_EXECUTED_SQL), {
            "uid": user_id,
            "today_start": today_start,
            "succeeded": OrderStatus.SUCCEEDED.value,
        }).scalar() or 0)


def _headline(metrics: dict[str, int | float]) -> str:
    """给出一句「今天先看什么」，按决策紧迫度排序，不堆数字。"""
    pending = int(metrics["pending_decisions"])
    savings = float(metrics["estimated_savings"])
    risk = int(metrics["risk_blocked_today"])
    new = int(metrics["new_opportunities"])
    if pending > 0:
        if savings > 0:
            return f"今天先看 {pending} 个待决策机会，预计可省 {_money(savings)}。"
        return f"今天先看 {pending} 个待决策机会，价格证据确认后再出手。"
    if risk > 0:
        return f"今天先处理 {risk} 个风险拦截，暂缓新机会。"
    if new > 0:
        return f"今天新增 {new} 个机会，暂无待决策，建议先观察。"
    return "今天暂时没有新机会，建议先补充采集或调整筛选条件。"


def _empty_state() -> dict[str, Any]:
    return {
        "title": "今天还没有机会数据",
        "description": "先建一个采集任务，或到配置页调整关键词与价格区间；有数据后这里会自动汇总。",
        "action": {"label": "去建第一个任务", "route": "/tasks"},
    }


def _build_briefing(
    *,
    today_start: datetime,
    opportunity: dict[str, Any],
    recommended: list[dict[str, Any]],
    risk_blocked: int,
    executed: int,
) -> dict[str, Any]:
    metrics = {
        "new_opportunities": opportunity["new_opportunities"],
        "pending_decisions": opportunity["pending_decisions"],
        "executed_today": executed,
        "risk_blocked_today": risk_blocked,
        "estimated_savings": opportunity["estimated_savings"],
    }
    empty = not any((
        metrics["new_opportunities"],
        metrics["pending_decisions"],
        metrics["executed_today"],
        metrics["risk_blocked_today"],
    ))
    return {
        "date": today_start.date().isoformat(),
        "timezone": "UTC",
        "headline": _headline(metrics),
        "metrics": metrics,
        "recommended": recommended,
        "empty": empty,
        "empty_state": _empty_state() if empty else None,
        "data_notes": {
            "estimated_savings_samples": opportunity["savings_samples"],
            "estimated_savings_basis": "任务最高可接受价 - 商品当前价（仅统计有 max_price 的待决策商品）",
            "risk_blocked_basis": "今日最新评估为 high 的商品数（按商品去重）",
        },
        "export": {
            "markdown": "/api/briefing/today.md",
            "filename": f"xianyu-briefing-{today_start.date().isoformat()}.md",
        },
        "generated_at": _utcnow().isoformat(timespec="seconds"),
    }


def _to_markdown(data: dict[str, Any]) -> str:
    metrics = data["metrics"]
    lines = [
        f"# 今日简报 · {data['date']}",
        "",
        f"> {data['headline']}",
        "",
        "## 关键数字",
        "",
        "| 指标 | 数值 |",
        "|---|---|",
        f"| 新增机会 | {metrics['new_opportunities']} |",
        f"| 待决策 | {metrics['pending_decisions']} |",
        f"| 已执行 | {metrics['executed_today']} |",
        f"| 风险拦截 | {metrics['risk_blocked_today']} |",
        f"| 预计可省 | {_money(float(metrics['estimated_savings']))} |",
        "",
    ]
    if data["recommended"]:
        lines.extend(["## 建议优先处理", ""])
        for idx, item in enumerate(data["recommended"], 1):
            lines.append(
                f"{idx}. **{item['title']}** — 当前 {_money(item['price'])}，"
                f"目标价 {_money(item['target_price'] or 0)}，"
                f"预计可省 {_money(item['estimated_saving'])}，评分 {item['score']}"
            )
        lines.append("")
    elif data["empty"]:
        state = data["empty_state"] or {}
        lines.extend(["## 空态", "", f"{state.get('title', '')}：{state.get('description', '')}", ""])
    lines.extend([
        "## 数据说明",
        "",
        f"- 统计窗口：{data['date']} 00:00 UTC 至当前",
        f"- 预计可省：{data['data_notes']['estimated_savings_basis']}，样本 {data['data_notes']['estimated_savings_samples']} 条",
        f"- 风险拦截：{data['data_notes']['risk_blocked_basis']}",
        "- 数据来源：本机 SQLite，未调用外部服务",
        "",
    ])
    return "\n".join(lines)


@cached_ttl(30, key_fn=lambda container, user_id="default": f"briefing_today:{user_id}")
async def _compute_briefing(container: Container, user_id: str) -> dict[str, Any]:
    """今日简报聚合（30s 缓存：总览首屏高频，数据分钟级变化）。"""
    today_start = _utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    engine = container.repo.engine
    opportunity = _query_opportunities(engine, user_id, today_start)
    recommended = _query_recommended(engine, user_id)
    risk_blocked = _query_risk_blocked(engine, user_id, today_start)
    executed = _query_executed(engine, user_id, today_start)
    return _build_briefing(
        today_start=today_start,
        opportunity=opportunity,
        recommended=recommended,
        risk_blocked=risk_blocked,
        executed=executed,
    )


@router.get("/briefing/today")
async def briefing_today(
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """总览首屏今日简报（JSON）。"""
    return await _compute_briefing(container, _resolve_user_id(request))


@router.get("/briefing/today.md")
async def briefing_today_markdown(
    request: Request,
    container: Container = Depends(get_container),
) -> Response:
    """今日简报 Markdown 下载（无外部依赖，可直接作为附件分享）。"""
    data = await _compute_briefing(container, _resolve_user_id(request))
    return Response(
        content=_to_markdown(data),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{data["export"]["filename"]}"',
        },
    )
