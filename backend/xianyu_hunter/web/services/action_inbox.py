"""行动中心统一收件箱读模型（FR-22）

为什么是「读模型」而不是让每个生产者各写一张表：价格、账号、执行、审批、周报的
事实分别落在 notifications / orders / opportunity_actions 和统计查询里，直接把
用户已读状态写回这些源表会污染它们各自的事务语义。这里每次读取先把当前来源投影成
统一卡片，再用 action_inbox 保存跨来源的已读状态；来源更新不会把已读卡片重新变
未读，旧通知中心标记过的已读也会在下次同步时带过来。

收口口径（只做五类，保持 Demo 的筛选语义）：
- approval：最近一次机会决策是 approve 且还没有真实订单承接；
- price：notifications.category=price；
- account：notifications.category=auth；
- execution：notifications.category=order/task + 最近订单（待支付/失败/演练/成功）；
- weekly：按 ISO 周聚合本机决策与执行记录，每周一条。

边界：T06778 只负责数据流与读/未读；动作卡执行、审计与失败回执留给 T06779。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, time, timedelta, timezone
from typing import Any, Iterable
from urllib.parse import quote

from sqlalchemy import case, desc, func, select, update

from xianyu_hunter.domain.notification import NotificationCategory
from xianyu_hunter.domain.order import OrderStatus
from xianyu_hunter.infra.db_models import (
    ActionInboxRow,
    ItemRow,
    NotificationRow,
    OpportunityActionRow,
    OrderRow,
    _utcnow,
)
from xianyu_hunter.infra.repository import Repository

# 类型是筛选标签的唯一契约；顺序决定前端 chip 顺序（Demo：全部/待审批/价格/账号/执行/周报）
INBOX_TYPE_VALUES: tuple[str, ...] = ("approval", "price", "account", "execution", "weekly")
INBOX_TYPE_LABELS: dict[str, str] = {
    "approval": "待审批",
    "price": "价格",
    "account": "账号",
    "execution": "执行",
    "weekly": "系统周报",
}

# 优先级不是消息等级，而是「用户现在要不要动手」；critical 先于 attention，结果和摘要沉底
INBOX_PRIORITY_VALUES: tuple[str, ...] = ("critical", "attention", "normal", "digest")
INBOX_PRIORITY_LABELS: dict[str, str] = {
    "critical": "紧急",
    "attention": "待处理",
    "normal": "进展",
    "digest": "参考",
}

_ACTIVE_ORDER_STATUS = {
    OrderStatus.PENDING_PAY.value,
    OrderStatus.TAKEOVER_PENDING.value,
}
_ORDER_TIMEOUT_THRESHOLD_MIN = 30
_WEEKLY_HOUR_UTC = 9

# 通知分类 → 收件箱类型。没有独立「审批」通知来源时，订单超时需要人工接管/放弃，
# 归入 execution 而不是硬造一个 approval；approval 只给真实机会审批，避免语义漂移。
_NOTIFICATION_TYPE = {
    NotificationCategory.PRICE.value: "price",
    NotificationCategory.AUTH.value: "auth",  # 构建时再映射为 account
    NotificationCategory.ORDER.value: "execution",
    NotificationCategory.TASK.value: "execution",
    NotificationCategory.CONFIG.value: "weekly",
    NotificationCategory.SYSTEM.value: "weekly",
}

_NOTIFICATION_SOURCE_LABEL = {
    "price": "盯盘提醒",
    "auth": "账号告警",
    "order": "订单告警",
    "task": "任务告警",
    "config": "系统通知",
    "system": "系统通知",
}


def _as_utc(value: datetime | None) -> datetime | None:
    """SQLite 读出的 DateTime 通常无 tzinfo；统一按 UTC 解释后再输出 +00:00。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    dt = _as_utc(value)
    return dt.isoformat(timespec="seconds") if dt else None


def _naive_utc_now() -> datetime:
    return _utcnow().replace(tzinfo=None)


def _item_id(user_id: str, item_key: str) -> str:
    """稳定短 id：同一用户的同一来源事件在重启/重复同步后仍是同一个动作卡编号。"""
    raw = f"xianyu-action-inbox:{user_id}:{item_key}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:24]


def _type_label(item_type: str) -> str:
    return INBOX_TYPE_LABELS.get(item_type, item_type)


def _priority_label(priority: str) -> str:
    return INBOX_PRIORITY_LABELS.get(priority, priority)


def _notification_priority(level: str, category: str) -> str:
    if category == NotificationCategory.AUTH.value:
        return "critical" if level == "err" else "attention"
    if category == NotificationCategory.ORDER.value:
        return "critical" if level in ("err", "warn") else "attention"
    if category == NotificationCategory.TASK.value:
        return "critical" if level == "err" else "attention"
    if category == NotificationCategory.PRICE.value:
        return "attention" if level in ("warn", "err") else "normal"
    return "attention" if level == "err" else "digest"


def _nested_dedup_ref(dedup: str, prefix: str) -> str | None:
    parts = dedup.split(":")
    if len(parts) >= 2 and parts[0] == prefix and parts[1]:
        return parts[1]
    return None


def _category_deep_link(category: str, existing: str, dedup: str) -> str | None:
    if category == NotificationCategory.AUTH.value:
        return "/accounts"
    if category == NotificationCategory.PRICE.value:
        # FR-08：price_watch 已把带 task/days 的证据卡深链写进 link；优先用它，
        # 只有旧通知没写 link 时才回退 dedup 解析出的 /items?focus=...
        if existing.startswith("/"):
            return existing
        ref = _nested_dedup_ref(dedup, "price_drop")
        return f"/items?focus={quote(ref, safe='')}" if ref else "/price"
    if category == NotificationCategory.ORDER.value:
        ref = _nested_dedup_ref(dedup, "order_timeout")
        return f"/orders?ref={quote(ref, safe='')}" if ref else "/orders"
    if category == NotificationCategory.TASK.value:
        return "/tasks"
    return None


def _notification_deep_link(row: dict[str, Any]) -> str:
    category = str(row.get("category") or "")
    dedup = str(row.get("dedup_key") or "")
    existing = str(row.get("link") or "")
    if existing.startswith("http://") or existing.startswith("https://"):
        return existing
    link = _category_deep_link(category, existing, dedup)
    if link is not None:
        return link
    if existing:
        return existing
    return "/inbox"


def _notification_item(row: dict[str, Any]) -> dict[str, Any] | None:
    category = str(row.get("category") or "")
    mapped = _NOTIFICATION_TYPE.get(category)
    if not mapped:
        return None
    item_type = "account" if mapped == "auth" else mapped
    level = str(row.get("level") or "info")
    notification_id = row.get("id")
    if notification_id is None:
        return None
    return {
        "item_key": f"notification:{notification_id}",
        "type": item_type,
        "priority": _notification_priority(level, category),
        "title": str(row.get("title") or "通知"),
        "body": str(row.get("message") or ""),
        "source": f"notifications/{category}",
        "source_label": _NOTIFICATION_SOURCE_LABEL.get(category, "站内通知"),
        "ref_type": "notification",
        "ref_id": str(notification_id),
        "deep_link": _notification_deep_link(row),
        "created_at": _as_utc(row.get("created_at")),
        "read_at": _as_utc(row.get("read_at")),
    }


def _approval_items(repo: Repository, user_id: str) -> list[dict[str, Any]]:
    """最近一次决策为 approve、且尚无真实订单承接的机会，投影为待审批卡。

    为什么不直接看 OpportunityStateRow：批准事实落在 opportunity_actions（FR-04 的
    审计表），状态覆盖表只存观察/忽略；以审计表为准才能让「批准过但执行还没接手」
    继续留在收件箱，直到执行链路产生订单。
    """
    with repo.engine.connect() as conn:
        rows = conn.execute(
            select(OpportunityActionRow)
            .where(OpportunityActionRow.user_id == user_id)
            .order_by(desc(OpportunityActionRow.created_at), desc(OpportunityActionRow.id))
            .limit(200)
        ).all()

    latest: dict[str, OpportunityActionRow] = {}
    for row in rows:
        latest.setdefault(row.item_id, row)

    # T08700 实测：服务端检查未通过时 batch_decide 会把本次 approve 落成 rejected，
    # 若只认 applied，卡片会在失败回执后立刻从收件箱消失（违反「失败不丢通知」）。
    # rejected 只可能来自检查失败（用户放弃审批写的是 ignore），保留卡片供修复后重试。
    approved_ids = [
        item_id
        for item_id, row in latest.items()
        if row.action == "approve" and row.status in ("applied", "rejected")
    ]
    if not approved_ids:
        return []

    with repo.engine.connect() as conn:
        active_item_ids = set(
            conn.execute(
                select(OrderRow.item_id)
                .where(
                    OrderRow.user_id == user_id,
                    OrderRow.item_id.in_(approved_ids),
                    OrderRow.type == "real",
                    OrderRow.status.in_(tuple(_ACTIVE_ORDER_STATUS)),
                )
            ).scalars().all()
        )
        item_rows = {
            row.id: row
            for row in conn.execute(
                select(ItemRow).where(ItemRow.id.in_(approved_ids), ItemRow.user_id == user_id)
            ).all()
        }

    out: list[dict[str, Any]] = []
    for item_id in approved_ids:
        if item_id in active_item_ids:
            continue
        item = item_rows.get(item_id)
        if item is None:
            continue
        action = latest[item_id]
        price = float(item.price or 0.0)
        rejected = action.status == "rejected"
        out.append({
            "item_key": f"approval:{item_id}",
            "type": "approval",
            "priority": "attention",
            "title": f"{item.title or item_id} 等待批准执行",
            "body": (
                f"上次批准未通过服务端检查，详见审计记录；复核后可重试。当前价格 ¥{price:,.2f}。"
                if rejected else
                f"当前价格 ¥{price:,.2f}；执行前会再次复核登录态、价格与卖家。"
            ),
            "source": "opportunity_actions",
            "source_label": "机会审批",
            "ref_type": "opportunity",
            "ref_id": item_id,
            "deep_link": f"/opportunities?focus={quote(item_id, safe='')}",
            "created_at": _as_utc(action.created_at),
            "read_at": None,
        })
    return out


def _pick_execution_choice(rows: list[OrderRow]) -> tuple[OrderRow, str, str] | None:
    for row in rows:
        if row.status in _ACTIVE_ORDER_STATUS:
            return row, "critical", "需要人工接管，否则超时会被取消"
        if row.type == "real" and row.status == OrderStatus.FAILED.value:
            return row, "critical", "执行失败，需要人工排查后重试"
        if row.type == "dry_run" and row.status == OrderStatus.DRY_RUN.value:
            return row, "normal", "演练完成，未产生真实订单"
        if row.type == "real" and row.status == OrderStatus.SUCCEEDED.value:
            return row, "normal", "订单已完成"
    return None


def _execution_head(row: OrderRow, order_no: Any) -> str:
    if row.status in _ACTIVE_ORDER_STATUS:
        return f"订单 #{order_no} 等待支付"
    if row.status == OrderStatus.FAILED.value:
        return f"订单 #{order_no} 执行失败"
    if row.type == "dry_run":
        return "演练完成：未产生真实订单"
    return f"订单 #{order_no} 已完成"


def _execution_item(repo: Repository, user_id: str, now: datetime | None = None) -> dict[str, Any] | None:
    """最近 7 天里最需要用户注意的一条执行记录。

    一条就够：收件箱是「现在要处理的事」，不是订单流水；同一时刻用户只需要知道
    当前卡住的单、最近失败或刚完成的演练。更早的历史仍在抢单记录页。
    """
    now_naive = _as_utc(now).replace(tzinfo=None) if now else _naive_utc_now()
    since = now_naive - timedelta(days=7)
    with repo.engine.connect() as conn:
        rows = conn.execute(
            select(OrderRow)
            .where(OrderRow.user_id == user_id, OrderRow.created_at >= since)
            .order_by(desc(OrderRow.created_at))
            .limit(40)
        ).all()
        if not rows:
            return None
        item_ids = {row.item_id for row in rows}
        items = {
            row.id: row
            for row in conn.execute(
                select(ItemRow).where(ItemRow.id.in_(item_ids), ItemRow.user_id == user_id)
            ).all()
        }

    chosen = _pick_execution_choice(rows)
    if chosen is None:
        return None
    row, priority, hint = chosen
    item = items.get(row.item_id)
    title = item.title if item and item.title else row.item_id
    order_no = row.order_no or row.id
    body_parts = [f"{title} · ¥{float(row.price or 0.0):,.2f}", hint]
    if row.error:
        body_parts.append(str(row.error))
    return {
        "item_key": f"execution:{row.id}",
        "type": "execution",
        "priority": priority,
        "title": _execution_head(row, order_no),
        "body": "；".join(body_parts),
        "source": "orders",
        "source_label": "抢单记录" if row.type != "dry_run" else "演练记录",
        "ref_type": "order",
        "ref_id": str(row.id),
        "deep_link": f"/orders?ref={quote(str(row.id), safe='')}",
        "created_at": _as_utc(row.created_at),
        "read_at": None,
    }


def _week_start(now: datetime) -> datetime:
    """ISO 周（周一 00:00 UTC）；周报只在周一 09:00 UTC 后展示，避免周日提前汇总。"""
    day = now.date() - timedelta(days=now.weekday())
    return datetime.combine(day, time.min)


def _weekly_item(repo: Repository, user_id: str, now: datetime) -> dict[str, Any]:
    start = _week_start(now)
    label_start = start.strftime("%m-%d")
    label_end = now.strftime("%m-%d")
    iso_year, iso_week, _ = now.isocalendar()
    item_key = f"weekly:{iso_year}-W{iso_week:02d}"

    with repo.engine.connect() as conn:
        decisions = int(conn.execute(
            select(func.count()).select_from(OpportunityActionRow).where(
                OpportunityActionRow.user_id == user_id,
                OpportunityActionRow.created_at >= start,
                OpportunityActionRow.status == "applied",
            )
        ).scalar() or 0)
        executions = int(conn.execute(
            select(func.count()).select_from(OrderRow).where(
                OrderRow.user_id == user_id,
                OrderRow.created_at >= start,
                OrderRow.type == "real",
                OrderRow.status == OrderStatus.SUCCEEDED.value,
            )
        ).scalar() or 0)
        pending = int(conn.execute(
            select(func.count()).select_from(OrderRow).where(
                OrderRow.user_id == user_id,
                OrderRow.created_at >= start,
                OrderRow.status.in_(tuple(_ACTIVE_ORDER_STATUS)),
            )
        ).scalar() or 0)

    if decisions == 0 and executions == 0:
        title = "本周行动周报：暂无新的决策或执行记录"
        body = f"统计区间 {label_start} 至 {label_end}；数据来自本机机会与订单记录，有新的决策后会自动更新。"
    else:
        title = f"本周行动周报：决策 {decisions} 个机会，完成 {executions} 单"
        body = (
            f"统计区间 {label_start} 至 {label_end}；决策 {decisions} 个，"
            f"真实完成 {executions} 单，待支付 {pending} 单。"
        )
    created = start.replace(hour=_WEEKLY_HOUR_UTC)
    if created > now:
        created = start
    return {
        "item_key": item_key,
        "type": "weekly",
        "priority": "digest",
        "title": title,
        "body": body,
        "source": "weekly_report",
        "source_label": "系统周报",
        "ref_type": "weekly",
        "ref_id": item_key,
        "deep_link": "/timeline",
        "created_at": created.replace(tzinfo=timezone.utc),
        "read_at": None,
    }


def build_inbox_items(repo: Repository, user_id: str, now: datetime | None = None) -> list[dict[str, Any]]:
    """聚合五类来源；同一 item_key 只保留一条，避免同一订单告警+订单记录双重展示。"""
    now_utc = _as_utc(now) if now else _utcnow()
    assert now_utc is not None
    now_naive = now_utc.replace(tzinfo=None)

    items: list[dict[str, Any]] = []
    with repo.engine.connect() as conn:
        notifications = conn.execute(
            select(NotificationRow)
            .where(NotificationRow.user_id == user_id)
            .order_by(desc(NotificationRow.created_at))
            .limit(200)
        ).all()
    for row in notifications:
        mapped = _notification_item({
            "id": row.id,
            "level": row.level,
            "category": row.category,
            "title": row.title,
            "message": row.message,
            "link": row.link,
            "dedup_key": row.dedup_key,
            "read_at": row.read_at,
            "created_at": row.created_at,
        })
        if mapped:
            items.append(mapped)

    items.extend(_approval_items(repo, user_id))
    execution = _execution_item(repo, user_id, now_naive)
    if execution:
        items.append(execution)
    items.append(_weekly_item(repo, user_id, now_naive))

    # 去重时保留更靠前的来源：notifications 的 order 告警已带更准确文案，
    # execution 投影只补「没有通知可看」的订单状态。
    deduped: dict[str, dict[str, Any]] = {}
    for item in items:
        deduped.setdefault(item["item_key"], item)
    return list(deduped.values())


def _upsert_items(repo: Repository, user_id: str, items: list[dict[str, Any]]) -> None:
    if not items:
        return
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    now = _utcnow()
    with repo.engine.begin() as conn:
        for item in items:
            stmt = sqlite_insert(ActionInboxRow).values(
                id=_item_id(user_id, item["item_key"]),
                item_key=item["item_key"],
                user_id=user_id,
                type=item["type"],
                priority=item["priority"],
                title=item["title"],
                body=item["body"],
                source=item["source"],
                source_label=item["source_label"],
                ref_type=item["ref_type"],
                ref_id=item["ref_id"],
                deep_link=item["deep_link"],
                status="open",
                read_at=item["read_at"],
                acted_at=None,
                created_at=item["created_at"],
                updated_at=now,
            )
            # 已读状态跨来源保留：来源更新只改展示字段；如果来源把 read_at 重置为
            # 新事件（reset_read=True），用新 created_at 判断并重新置未读。
            read_at_expr = case(
                (ActionInboxRow.read_at.is_(None), stmt.excluded.read_at),
                (ActionInboxRow.read_at < stmt.excluded.created_at, stmt.excluded.read_at),
                else_=ActionInboxRow.read_at,
            )
            status_expr = case(
                (ActionInboxRow.status.in_(("acted", "dismissed")), ActionInboxRow.status),
                else_="open",
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["user_id", "item_key"],
                set_={
                    "type": stmt.excluded.type,
                    "priority": stmt.excluded.priority,
                    "title": stmt.excluded.title,
                    "body": stmt.excluded.body,
                    "source": stmt.excluded.source,
                    "source_label": stmt.excluded.source_label,
                    "ref_type": stmt.excluded.ref_type,
                    "ref_id": stmt.excluded.ref_id,
                    "deep_link": stmt.excluded.deep_link,
                    "read_at": read_at_expr,
                    "status": status_expr,
                    "updated_at": stmt.excluded.updated_at,
                },
            )
            conn.execute(stmt)


def _row_to_item(row: ActionInboxRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "item_key": row.item_key,
        "type": row.type,
        "type_label": _type_label(row.type),
        "priority": row.priority,
        "priority_label": _priority_label(row.priority),
        "title": row.title,
        "body": row.body,
        "source": row.source,
        "source_label": row.source_label,
        "ref_type": row.ref_type,
        "ref_id": row.ref_id,
        "deep_link": row.deep_link,
        "status": row.status,
        "read_at": _iso(row.read_at),
        "acted_at": _iso(row.acted_at),
        "created_at": _iso(row.created_at),
        "unread": row.read_at is None,
    }


def _age_minutes(created_at: datetime | None, now: datetime) -> int | None:
    created = _as_utc(created_at)
    if created is None:
        return None
    return max(0, int((now - created).total_seconds() // 60))


def _inbox_sort_key(row: ActionInboxRow) -> tuple[int, float]:
    return (
        INBOX_PRIORITY_VALUES.index(row.priority)
        if row.priority in INBOX_PRIORITY_VALUES
        else len(INBOX_PRIORITY_VALUES),
        -_as_utc(row.created_at).timestamp() if row.created_at else 0,
    )


def _count_inbox_rows(rows: list[ActionInboxRow]) -> tuple[dict[str, int], dict[str, int], int]:
    type_counts = dict.fromkeys(INBOX_TYPE_VALUES, 0)
    priority_counts = dict.fromkeys(INBOX_PRIORITY_VALUES, 0)
    unread = 0
    for row in rows:
        if row.type in type_counts:
            type_counts[row.type] += 1
        if row.priority in priority_counts:
            priority_counts[row.priority] += 1
        if row.read_at is None:
            unread += 1
    return type_counts, priority_counts, unread


def _filter_inbox_rows(
    rows: list[ActionInboxRow], types: Iterable[str] | None,
    read_status: str | None, priority: str | None,
) -> tuple[list[ActionInboxRow], list[str]]:
    normalized_types = [t for t in (types or []) if t in INBOX_TYPE_VALUES]
    if priority and priority in INBOX_PRIORITY_VALUES:
        rows = [row for row in rows if row.priority == priority]
    elif priority:
        rows = []
    if normalized_types:
        rows = [row for row in rows if row.type in normalized_types]
    if read_status == "unread":
        return [row for row in rows if row.read_at is None], normalized_types
    if read_status == "read":
        return [row for row in rows if row.read_at is not None], normalized_types
    return rows, normalized_types


def _build_inbox_groups(mapped: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups = []
    for p in INBOX_PRIORITY_VALUES:
        group_items = [item for item in mapped if item["priority"] == p]
        if group_items:
            groups.append({
                "priority": p,
                "priority_label": INBOX_PRIORITY_LABELS[p],
                "items": group_items,
                "total": len(group_items),
                "unread": sum(1 for item in group_items if item["unread"]),
            })
    return groups


class ActionInboxService:
    """收件箱服务：同步来源 → 查统一表 → 返回分组列表与计数。"""

    def __init__(self, repo: Repository):
        self.repo = repo

    def sync(self, user_id: str, now: datetime | None = None) -> list[dict[str, Any]]:
        items = build_inbox_items(self.repo, user_id, now=now)
        _upsert_items(self.repo, user_id, items)
        return items

    def _load_inbox_rows(self, user_id: str, keys: list[str]) -> list[ActionInboxRow]:
        with self.repo.engine.connect() as conn:
            rows = conn.execute(
                select(ActionInboxRow)
                .where(
                    ActionInboxRow.user_id == user_id,
                    ActionInboxRow.item_key.in_(keys),
                    ActionInboxRow.status == "open",
                )
            ).all()
        rows.sort(key=_inbox_sort_key)
        return rows

    def _decorate_inbox_page(
        self, page: list[ActionInboxRow], now_utc: datetime,
    ) -> list[dict[str, Any]]:
        mapped = [_row_to_item(row) for row in page]
        from xianyu_hunter.web.services.action_cards import build_action_cards

        for item, row in zip(mapped, page):
            item["actions"] = build_action_cards(self.repo, row)
            item["age_minutes"] = _age_minutes(
                datetime.fromisoformat(item["created_at"].replace("Z", "+00:00")),
                now_utc,
            )
        return mapped

    def list(
        self,
        user_id: str,
        *,
        types: Iterable[str] | None = None,
        read_status: str | None = None,
        priority: str | None = None,
        limit: int = 50,
        offset: int = 0,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_utc = _as_utc(now) if now else _utcnow()
        assert now_utc is not None
        items = self.sync(user_id, now=now_utc)
        keys = [item["item_key"] for item in items]
        if not keys:
            return self._empty_response(types=types, limit=limit, offset=offset, now=now_utc)

        rows = self._load_inbox_rows(user_id, keys)
        type_counts, priority_counts, unread = _count_inbox_rows(rows)
        rows, normalized_types = _filter_inbox_rows(rows, types, read_status, priority)
        total = len(rows)
        page = rows[offset:offset + limit]
        mapped = self._decorate_inbox_page(page, now_utc)
        groups = _build_inbox_groups(mapped)

        return {
            "items": mapped,
            "groups": groups,
            "total": total,
            "limit": limit,
            "offset": offset,
            "counts": {
                "total": total,
                "unread": unread,
                "by_type": type_counts,
                "by_priority": priority_counts,
            },
            "filters": {
                "types": normalized_types,
                "read": read_status,
                "priority": priority,
            },
            "summary": self._summary(rows, now_utc),
            "types": [
                {"value": t, "label": INBOX_TYPE_LABELS[t], "count": type_counts[t]}
                for t in INBOX_TYPE_VALUES
            ],
            "priorities": [
                {"value": p, "label": INBOX_PRIORITY_LABELS[p], "count": priority_counts[p]}
                for p in INBOX_PRIORITY_VALUES
            ],
            "generated_at": now_utc.isoformat(timespec="seconds"),
        }

    @staticmethod
    def _summary(rows: list[ActionInboxRow], now: datetime) -> dict[str, Any]:
        today = now.date()
        week_start = _week_start(now.replace(tzinfo=None))
        processed_today = 0
        responses: list[float] = []
        week_total = 0
        week_read = 0
        for row in rows:
            read_at = _as_utc(row.read_at)
            created = _as_utc(row.created_at)
            if read_at and read_at.date() == today:
                processed_today += 1
            if read_at and created:
                responses.append((read_at - created).total_seconds() / 60)
            if created and created.replace(tzinfo=None) >= week_start:
                week_total += 1
                if row.read_at is not None:
                    week_read += 1
        avg = round(sum(responses) / len(responses), 1) if responses else None
        rate = round((week_read / week_total) * 100, 1) if week_total else 0.0
        return {
            "pending": sum(1 for row in rows if row.read_at is None),
            "processed_today": processed_today,
            "avg_response_minutes": avg,
            "weekly_rate": rate,
        }

    @staticmethod
    def _empty_response(*, types: Iterable[str] | None, limit: int, offset: int, now: datetime) -> dict[str, Any]:
        return {
            "items": [],
            "groups": [],
            "total": 0,
            "limit": limit,
            "offset": offset,
            "counts": {
                "total": 0,
                "unread": 0,
                "by_type": dict.fromkeys(INBOX_TYPE_VALUES, 0),
                "by_priority": dict.fromkeys(INBOX_PRIORITY_VALUES, 0),
            },
            "filters": {"types": list(types or []), "read": None, "priority": None},
            "summary": {
                "pending": 0,
                "processed_today": 0,
                "avg_response_minutes": None,
                "weekly_rate": 0.0,
            },
            "types": [
                {"value": t, "label": INBOX_TYPE_LABELS[t], "count": 0}
                for t in INBOX_TYPE_VALUES
            ],
            "priorities": [
                {"value": p, "label": INBOX_PRIORITY_LABELS[p], "count": 0}
                for p in INBOX_PRIORITY_VALUES
            ],
            "generated_at": now.isoformat(timespec="seconds"),
        }

    def mark_read(self, user_id: str, item_ids: list[str]) -> dict[str, Any]:
        ids = [str(x).strip() for x in item_ids if str(x).strip()]
        if not ids:
            return {"ok": True, "updated": 0, "requested": 0, "notifications": 0}
        now = _utcnow()
        notification_ids: list[int] = []
        with self.repo.engine.begin() as conn:
            rows = conn.execute(
                select(ActionInboxRow).where(
                    ActionInboxRow.user_id == user_id,
                    ActionInboxRow.id.in_(ids),
                    ActionInboxRow.status == "open",
                )
            ).all()
            for row in rows:
                if row.ref_type == "notification" and row.ref_id:
                    try:
                        notification_ids.append(int(row.ref_id))
                    except (TypeError, ValueError):
                        pass
            updated = int(conn.execute(
                update(ActionInboxRow)
                .where(
                    ActionInboxRow.user_id == user_id,
                    ActionInboxRow.id.in_(ids),
                    ActionInboxRow.status == "open",
                    ActionInboxRow.read_at.is_(None),
                )
                .values(read_at=now)
            ).rowcount or 0)

        notified = 0
        for nid in notification_ids:
            if self.repo.mark_notification_read(nid, user_id=user_id):
                notified += 1
        return {
            "ok": True,
            "updated": updated,
            "requested": len(ids),
            "notifications": notified,
        }

    def mark_all_read(self, user_id: str, now: datetime | None = None) -> dict[str, Any]:
        items = self.sync(user_id, now=now)
        keys = [item["item_key"] for item in items]
        now_dt = _utcnow()
        notification_ids: list[int] = []
        updated = 0
        if keys:
            with self.repo.engine.begin() as conn:
                rows = conn.execute(
                    select(ActionInboxRow).where(
                        ActionInboxRow.user_id == user_id,
                        ActionInboxRow.item_key.in_(keys),
                        ActionInboxRow.status == "open",
                        ActionInboxRow.read_at.is_(None),
                    )
                ).all()
                for row in rows:
                    if row.ref_type == "notification" and row.ref_id:
                        try:
                            notification_ids.append(int(row.ref_id))
                        except (TypeError, ValueError):
                            pass
                updated = int(conn.execute(
                    update(ActionInboxRow)
                    .where(
                        ActionInboxRow.user_id == user_id,
                        ActionInboxRow.item_key.in_(keys),
                        ActionInboxRow.status == "open",
                        ActionInboxRow.read_at.is_(None),
                    )
                    .values(read_at=now_dt)
                ).rowcount or 0)
        notified = 0
        for nid in notification_ids:
            if self.repo.mark_notification_read(nid, user_id=user_id):
                notified += 1
        # 执行全部已读时同时清理旧通知中心的未读，避免两套页面统计不一致。上面逐条同步已经改过的行不会重复计数，这里只补收件箱之外的历史通知。
        notified += self.repo.mark_all_notifications_read(user_id=user_id)
        return {"ok": True, "updated": updated, "notifications": notified}

    def notification_counts(self, user_id: str) -> dict[str, int]:
        """旧通知中心的角标口径；UnifiedInbox 的角标走 list 的 unread."""
        return {
            "unread": self.repo.count_notifications(status="unread", user_id=user_id),
            "read": self.repo.count_notifications(status="read", user_id=user_id),
            "total": self.repo.count_notifications(status=None, user_id=user_id),
        }


def parse_types(raw: list[str] | None) -> list[str]:
    """兼容 `type=price,account` 与重复参数两种写法；未知值交给 API 层报 400。"""
    if not raw:
        return []
    out: list[str] = []
    for part in raw:
        for chunk in str(part).split(","):
            chunk = chunk.strip()
            if chunk and chunk not in out:
                out.append(chunk)
    return out
