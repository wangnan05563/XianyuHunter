"""NFR-04 Outbox 投递服务（T06804）

契约：
- enqueue 幂等：dedup_key 冲突不新建（同一事件重复入队 → 投递意图恒 1 条）；
- dispatch_pending：先取 due pending 行，外发成功才置 sent（mark 前崩溃 →
  行保持 pending → 重发 = 至少一次；消费端凭 dedup_key 幂等收敛为恰好一次）；
- 失败退避 2^attempts*base 秒，attempts>=max_attempts 置 dead（不丢、可查）；
- 本模块任何 DB 异常不冒泡到通知主链路（辅助可靠性层，不得反噬生产）。

实现纪律：Repository.engine 走 Core Connection 口径（无 ORM Session.add），
全部使用 table.insert()/update() 显式语句。
"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from xianyu_hunter.infra.db_models import NotificationOutboxRow

logger = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_BASE_S = 30.0

_T = NotificationOutboxRow.__table__


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def make_dedup_key(event_type: str, task_id: str | None, item_id: str | None,
                   extra: str = "") -> str:
    """固定四段冒号拼接，保留位置语义避免 a:b 与 a:: 类碰撞"""
    return f"{event_type}:{task_id or ''}:{item_id or ''}:{extra or ''}"


class OutboxService:
    def __init__(self, engine, max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                 backoff_base_s: float = DEFAULT_BACKOFF_BASE_S):
        self._engine = engine
        self._max_attempts = max_attempts
        self._backoff_base_s = backoff_base_s
        self._lock = threading.Lock()

    def enqueue(self, event_type: str, dedup_key: str, payload: dict[str, Any],
                user_id: str = "default") -> int | None:
        """落一条投递意图；重复 dedup_key 返回 None（幂等，不新建）"""
        try:
            with self._engine.begin() as conn:
                exists = conn.execute(
                    _T.select().where(_T.c.dedup_key == dedup_key).with_only_columns(_T.c.id)
                ).first()
                if exists:
                    return None
                res = conn.execute(_T.insert().values(
                    user_id=user_id, event_type=event_type,
                    payload_json=json.dumps(payload, ensure_ascii=False, default=str),
                    dedup_key=dedup_key, status="pending", attempts=0,
                    next_retry_at=_utcnow(), created_at=_utcnow(),
                ))
                return int(res.inserted_primary_key[0])
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[outbox] enqueue 失败（不阻断主链路）: {e}")
            return None

    def due_rows(self, limit: int = 50, now: datetime | None = None) -> list[dict[str, Any]]:
        now = now or _utcnow()
        with self._engine.connect() as conn:
            rows = conn.execute(
                _T.select().where(_T.c.status == "pending", _T.c.next_retry_at <= now)
                .order_by(_T.c.next_retry_at, _T.c.id).limit(limit)
            ).mappings().all()
            return [dict(r) for r in rows]

    def dispatch_pending(self, send_fn: Callable[[dict[str, Any]], bool],
                         limit: int = 50, now: datetime | None = None) -> dict[str, int]:
        """逐条外发 due 行。send_fn(payload)->True 成功；False/异常 → 退避重试。

        返回 {"sent": n, "retried": n, "dead": n}
        """
        now = now or _utcnow()
        stats = {"sent": 0, "retried": 0, "dead": 0}
        for row in self.due_rows(limit=limit, now=now):
            payload = json.loads(row["payload_json"] or "{}")
            err = "send returned False"
            try:
                ok = bool(send_fn(payload))
            except Exception as e:  # noqa: BLE001 - 含网络断/超时
                ok = False
                err = f"{type(e).__name__}: {e}"
            with self._lock, self._engine.begin() as conn:
                cur = conn.execute(
                    _T.select().where(_T.c.id == row["id"]).with_only_columns(
                        _T.c.status, _T.c.attempts)
                ).first()
                if cur is None or cur[0] != "pending":
                    continue  # 已被并发路径置终态，跳过（幂等）
                attempts = cur[1] + 1
                if ok:
                    conn.execute(_T.update().where(_T.c.id == row["id"]).values(
                        status="sent", sent_at=_utcnow(), attempts=attempts))
                    stats["sent"] += 1
                else:
                    values: dict[str, Any] = {"attempts": attempts, "last_error": err[:500]}
                    if attempts >= self._max_attempts:
                        values["status"] = "dead"
                        stats["dead"] += 1
                    else:
                        values["next_retry_at"] = now + timedelta(
                            seconds=self._backoff_base_s * (2 ** attempts))
                        stats["retried"] += 1
                    conn.execute(_T.update().where(_T.c.id == row["id"]).values(**values))
        return stats

    def mark_sent(self, row_id: int) -> None:
        try:
            with self._engine.begin() as conn:
                conn.execute(
                    _T.update().where(_T.c.id == row_id, _T.c.status == "pending")
                    .values(status="sent", sent_at=_utcnow(),
                            attempts=_T.c.attempts + 1)
                )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[outbox] mark_sent 失败: {e}")

    def counts(self) -> dict[str, int]:
        with self._engine.connect() as conn:
            rows = conn.execute(_T.select().with_only_columns(_T.c.status)).all()
            out = {"pending": 0, "sent": 0, "dead": 0}
            for (st,) in rows:
                out[st] = out.get(st, 0) + 1
            return out

    def prune(self, sent_days: int = 7, dead_days: int = 30,
              now: datetime | None = None) -> dict[str, int]:
        """清理已收尾行，防止接入生产后表无限膨胀

        - sent：保留 7 天（供排障追查最近一次投递）；
        - dead：保留 30 天（长期可见的失败证据，便于人工复盘）；
        - pending 永不删除：未完成的投递意图必须保留到收敛。
        """
        now = now or _utcnow()
        stats = {"sent": 0, "dead": 0}
        try:
            with self._engine.begin() as conn:
                sent_cut = now - timedelta(days=sent_days)
                dead_cut = now - timedelta(days=dead_days)
                stats["sent"] = int(conn.execute(
                    _T.delete().where(_T.c.status == "sent", _T.c.sent_at <= sent_cut)
                ).rowcount or 0)
                stats["dead"] = int(conn.execute(
                    _T.delete().where(_T.c.status == "dead", _T.c.created_at <= dead_cut)
                ).rowcount or 0)
        except Exception as e:  # noqa: BLE001 —— 清理失败不得反噬主链路
            logger.warning(f"[outbox] prune 失败: {e}")
        return stats
