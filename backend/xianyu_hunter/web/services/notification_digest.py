"""通知摘要与免打扰策略引擎（FR-24）

职责边界：
- 判定事件是否可穿透免打扰（severity / event type 可配置）；
- 被抑制的事件持久化到 notification_digest_items，按小时/天合并；
- 摘要落成一条 notifications 行，从而自动进入行动中心（可查看/已读）；
- 同一事件在同一窗口只占一条，摘要只收口一次；摘要正文保留每个条目的深链。

不做的事：
- 不复制 EventBus 的订阅规则；
- 不在本模块起线程/定时器；由 NotifierHub 发送下一事件、行动中心拉取或
  /api/notifier/digest/flush 显式触发收口，沿用项目「零侵入」原则；
- 不把原始 payload 暴露给前端，只返回标题/计数/深链。
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from loguru import logger

from xianyu_hunter.domain.events import Event, EventType
from xianyu_hunter.domain.notification import NotificationCategory
from xianyu_hunter.infra.db_models import _utcnow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.infra.yaml_config import QuietHoursConfig
from xianyu_hunter.modules.notifier.quiet_hours import is_quiet_now, _parse_hhmm, should_bypass

DIGEST_INTERVAL_VALUES: tuple[str, ...] = ("hour", "day")
DIGEST_SEVERITY_VALUES: tuple[str, ...] = ("critical", "important", "info")

# 事件类型 → 摘要条目标题；未列出的类型退化为事件名
_EVENT_TITLES: dict[str, str] = {
    EventType.PRICE_DROPPED.value: "降价提醒",
    EventType.EVAL_PASSED.value: "评估通过",
    EventType.EVAL_REJECTED.value: "评估未通过",
    EventType.EVAL_SCORED.value: "评估完成",
    EventType.BUY_SUCCEEDED.value: "已拍下待支付",
    EventType.BUY_FAILED.value: "抢单失败",
    EventType.AUTH_EXPIRED.value: "登录态过期",
    EventType.AUTH_COOKIE_SELF_HEAL.value: "Cookie 自愈",
    EventType.TASK_ERROR.value: "任务异常",
    EventType.TASK_STARTED.value: "任务启动",
    EventType.TASK_STOPPED.value: "任务停止",
    EventType.TASK_PAUSED.value: "任务暂停",
    EventType.RISK_PAUSED.value: "风控暂停",
    EventType.RISK_RESUMED.value: "风控恢复",
    EventType.ITEM_DISCOVERED.value: "发现商品",
    EventType.IM_DISCONNECTED.value: "IM 断线",
    EventType.IM_CONNECTED.value: "IM 恢复",
}

_DIGEST_INBOX_LINK = '/inbox?priority=digest'

# 不参与事件身份判定的载荷字段：同一条业务事件重试时这些字段会变化
_VOLATILE_PAYLOAD_KEYS = frozenset({
    "timestamp", "created_at", "updated_at", "now", "request_id", "trace_id",
    "run_id", "message", "title", "summary", "description",
})


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _event_user(event: Event) -> str:
    return str(getattr(event, "user_id", "") or "default")


def bucket_key_for(now: datetime, interval: str) -> str:
    """小时/天窗口键；用 UTC，与数据库时间口径保持一致"""
    now_utc = _as_utc(now) or _utcnow()
    if interval == "day":
        return f"day:{now_utc.strftime('%Y-%m-%d')}"
    return f"hour:{now_utc.strftime('%Y-%m-%dT%H')}"


def _bucket_end(bucket_key: str) -> datetime | None:
    """窗口结束时间（UTC）；用于判断该窗口是否可以收口"""
    try:
        prefix, raw = bucket_key.split(":", 1)
    except ValueError:
        return None
    try:
        if prefix == "hour":
            start = datetime.strptime(raw, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc)
            return start + timedelta(hours=1)
        if prefix == "day":
            start = datetime.strptime(raw, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            return start + timedelta(days=1)
    except ValueError:
        return None
    return None


def _bucket_range_label(bucket_keys: list[str]) -> str:
    """给摘要标题一个可读范围，不把 8 个夜间窗口拆成 8 条推送"""
    labels: list[str] = []
    for key in bucket_keys:
        try:
            prefix, raw = key.split(":", 1)
        except ValueError:
            continue
        if prefix == "hour":
            labels.append(raw.replace("T", " ") + ":00")
        elif prefix == "day":
            labels.append(raw)
    if not labels:
        return ""
    if len(labels) == 1:
        return labels[0]
    return f"{labels[0]} ~ {labels[-1]}"


def _event_key(event: Event) -> str:
    """稳定事件身份：同类型+同任务/商品+关键载荷只算一次"""
    payload = event.payload if isinstance(event.payload, dict) else {}
    stable_payload = {
        str(k): str(v)
        for k, v in payload.items()
        if str(k) not in _VOLATILE_PAYLOAD_KEYS and not str(k).startswith("_")
    }
    raw = json.dumps(
        {
            "type": event.type.value,
            "task_id": event.task_id or "",
            "item_id": event.item_id or "",
            "payload": stable_payload,
        },
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]


def _event_title(event: Event) -> str:
    payload = event.payload if isinstance(event.payload, dict) else {}
    for key in ("title", "item_title", "subject", "name"):
        value = payload.get(key)
        if value:
            return str(value)[:120]
    return _EVENT_TITLES.get(event.type.value, event.type.value)


def _event_body(event: Event) -> str:
    payload = event.payload if isinstance(event.payload, dict) else {}
    for key in ("message", "summary", "description", "reason"):
        value = payload.get(key)
        if value:
            return str(value)[:300]
    if event.item_id:
        return f"商品 {event.item_id}"
    if event.task_id:
        return f"任务 {event.task_id}"
    return ""


def _event_deep_link(event: Event) -> str:
    payload = event.payload if isinstance(event.payload, dict) else {}
    for key in ("deep_link", "link", "url"):
        value = payload.get(key)
        if isinstance(value, str) and value.startswith("/"):
            return value
    if event.item_id:
        return f"/items?focus={quote(str(event.item_id), safe='')}"
    if event.task_id:
        return f"/tasks?task={quote(str(event.task_id), safe='')}"
    if event.type in (EventType.AUTH_EXPIRED, EventType.AUTH_COOKIE_SELF_HEAL,
                      EventType.LOGIN_EXPIRED):
        return "/accounts"
    return _DIGEST_INBOX_LINK


class NotificationDigestService:
    """通知摘要服务：入队 → 收口 → 生成摘要通知"""

    def __init__(
        self,
        repo: Repository,
        *,
        config_provider: Callable[[], QuietHoursConfig | None],
    ):
        self.repo = repo
        self._config_provider = config_provider

    def config(self) -> QuietHoursConfig | None:
        try:
            return self._config_provider()
        except Exception:  # noqa: BLE001
            logger.warning("[digest] 读取免打扰配置失败", exc_info=True)
            return None

    def record_suppressed(self, event: Event, now: datetime | None = None) -> bool:
        """记录一条被免打扰抑制的事件；同一窗口同一事件只累加 count"""
        cfg = self.config()
        if cfg is None or not cfg.digest_enabled:
            return False
        now_utc = _as_utc(now) or _utcnow()
        try:
            self.repo.upsert_digest_item(
                user_id=_event_user(event),
                event_key=_event_key(event),
                bucket_key=bucket_key_for(now_utc, cfg.digest_interval),
                event_type=event.type.value,
                severity=str(event.severity or "info"),
                task_id=event.task_id or "",
                item_id=event.item_id or "",
                title=_event_title(event),
                body=_event_body(event),
                deep_link=_event_deep_link(event),
                payload_json=json.dumps(
                    event.payload if isinstance(event.payload, dict) else {},
                    ensure_ascii=False, sort_keys=True, default=str,
                )[:4000],
                seen_at=now_utc,
            )
            return True
        except Exception:  # noqa: BLE001
            # 摘要入队失败不能影响主推送链路
            logger.warning("[digest] 记录免打扰事件失败", exc_info=True)
            return False

    def pending(self, user_id: str) -> dict[str, Any]:
        """摘要预览：不返回原始载荷，只给标题/计数/深链"""
        cfg = self.config()
        interval = cfg.digest_interval if cfg else "hour"
        items = self.repo.list_digest_items(user_id=user_id, status="pending", limit=200)
        buckets = self.repo.list_pending_digest_buckets(user_id=user_id)
        return {
            "enabled": bool(cfg and cfg.digest_enabled),
            "interval": interval,
            "pending_count": sum(int(item.get("count") or 0) for item in items),
            "item_count": len(items),
            "buckets": [
                {
                    "bucket_key": bucket["bucket_key"],
                    "item_count": bucket["item_count"],
                    "event_count": bucket["event_count"],
                    "first_seen_at": _as_utc(bucket["first_seen_at"]).isoformat()
                    if _as_utc(bucket["first_seen_at"]) else None,
                    "last_seen_at": _as_utc(bucket["last_seen_at"]).isoformat()
                    if _as_utc(bucket["last_seen_at"]) else None,
                }
                for bucket in buckets
            ],
            "items": [
                {
                    "event_type": item["event_type"],
                    "severity": item["severity"],
                    "title": item["title"],
                    "body": item["body"],
                    "count": item["count"],
                    "deep_link": item["deep_link"],
                    "first_seen_at": _as_utc(item["first_seen_at"]).isoformat()
                    if _as_utc(item["first_seen_at"]) else None,
                    "last_seen_at": _as_utc(item["last_seen_at"]).isoformat()
                    if _as_utc(item["last_seen_at"]) else None,
                }
                for item in items
            ],
        }

    def flush_due(
        self,
        user_id: str,
        *,
        now: datetime | None = None,
        max_buckets: int = 24,
    ) -> list[Event]:
        """收口已到期的窗口，返回生成的摘要事件（供 NotifierHub 外发）

        免打扰仍在生效时不收口：夜间摘要必须在免打扰结束后再送达，
        否则「免打扰」形同虚设。重复调用无待发条目时返回 []。
        """
        cfg = self.config()
        if cfg is not None and is_quiet_now(cfg, now):
            return []
        now_utc = _as_utc(now) or _utcnow()
        interval = cfg.digest_interval if cfg else "hour"
        due_buckets = self._due_buckets(user_id, interval, now_utc, max_buckets)
        if not due_buckets:
            return []
        items = self.repo.list_digest_items(
            user_id=user_id, bucket_keys=due_buckets, status="pending", limit=1000
        )
        if not items:
            return []
        return [self._materialize_summary(user_id, due_buckets, items, interval)]

    def _due_buckets(  # NOSONAR - 小时/天窗口到期判定与 digest_time 门禁顺序展开，便于对照口径
        self, user_id: str, interval: str, now: datetime, max_buckets: int
    ) -> list[str]:
        """到期窗口：小时模式取已结束的小时；天模式仅在 digest_time 后取昨日及更早"""
        buckets = self.repo.list_pending_digest_buckets(user_id=user_id)
        due: list[str] = []
        for bucket in buckets:
            key = str(bucket["bucket_key"])
            if not key.startswith(f"{interval}:"):
                continue
            end = _bucket_end(key)
            if end is None or end > now:
                continue
            if interval == "day":
                cfg = self.config()
                gate = _parse_hhmm(cfg.digest_time if cfg else "09:00")
                # 今日窗口还没结束，只有昨日以前才可发
                if now.time() < gate:
                    # 未到每日摘要时间，所有天窗口都先压住
                    continue
                if key == bucket_key_for(now, "day"):
                    continue
            due.append(key)
            if len(due) >= max_buckets:
                break
        return due

    def _materialize_summary(
        self,
        user_id: str,
        bucket_keys: list[str],
        items: list[dict],
        interval: str,
    ) -> Event:
        """生成摘要通知；若同一窗口已生成过则只把条目归入旧摘要，不重复推送"""
        digest_key = f"digest:{interval}:{bucket_keys[0]}" if len(bucket_keys) == 1 else (
            f"digest:{interval}:{bucket_keys[0]}~{bucket_keys[-1]}"
        )
        existing = self.repo.get_notification_by_dedup(dedup_key=digest_key, user_id=user_id)
        item_ids = [int(item["id"]) for item in items]
        if existing:
            self.repo.mark_digest_items_included(
                user_id=user_id, item_ids=item_ids, digest_key=digest_key
            )
            return self._summary_event(
                user_id, str(existing.get("title") or "通知摘要"),
                str(existing.get("message") or ""), str(existing.get("link") or _DIGEST_INBOX_LINK),
                digest_key,
            )

        total = sum(int(item.get("count") or 0) for item in items)
        range_label = _bucket_range_label(bucket_keys)
        title = f"通知摘要 · {'每小时' if interval == 'hour' else '每日'} · {total} 条"
        if len(bucket_keys) > 1:
            title = f"通知摘要 · 合并 {len(bucket_keys)} 个时段 · {total} 条"

        lines = [
            f"免打扰期间暂存 {total} 条事件（{len(items)} 类），已合并为一条摘要。",
            f"统计区间：{range_label}" if range_label else "",
            "",
        ]
        for item in items[:8]:
            count = int(item.get("count") or 0)
            count_text = f" ×{count}" if count > 1 else ""
            lines.append(
                f"• [{item['title']}{count_text}]({item['deep_link']})"
                f"（{item['severity']}）"
            )
        if len(items) > 8:
            lines.append(f"• …另有 {len(items) - 8} 类事件")
        lines.append("")
        lines.append("完整摘要入口：/inbox?priority=digest")
        message = "\n".join(lines).strip()

        row = self.repo.add_notification(
            level="info",
            category=NotificationCategory.SYSTEM.value,
            title=title,
            message=message[:4000],
            link=_DIGEST_INBOX_LINK,
            dedup_key=digest_key,
            reset_read=True,
            user_id=user_id,
        )
        self.repo.mark_digest_items_included(
            user_id=user_id, item_ids=item_ids, digest_key=digest_key
        )
        logger.info(
            f"[digest] 生成摘要 user={user_id} buckets={len(bucket_keys)} "
            f"items={len(items)} total={total} notification={row.get('id')}"
        )
        return self._summary_event(
            user_id, title, message, _DIGEST_INBOX_LINK, digest_key
        )

    @staticmethod
    def _summary_event(
        user_id: str, title: str, message: str, link: str, digest_key: str
    ) -> Event:
        return Event(
            type=EventType.NOTIFY_SENT,
            payload={
                "digest": True,
                "title": title,
                "message": message,
                "link": link,
                "digest_key": digest_key,
            },
            severity="important",
            user_id=user_id,
        )
