"""NFR-04 Outbox 投递服务（T06804）

契约：
- enqueue 幂等：同一个事件实例（dedup_key 相同）重复入队只 1 条；
  不同时刻发生的同类事件各自入队（key 含事件身份与时间戳），否则「首条之后
  同类事件永远不再受 Outbox 保护」；
- dispatch_pending：先原子抢占 due 行（短租约），再外发；成功才置 sent。
  进程在 send 与 mark 之间崩溃 → 租约到期后行仍 pending 并被重发 = 至少一次。
  ⚠ 渠道侧（Telegram/企微等）没有幂等键，at-least-once 在「对端已收到但本地
  mark 未落库」时会重复触达，dedup_key 只能防同一实例重复入队，不能承诺恰好一次；
- 失败退避 2^attempts*base 秒，attempts>=max_attempts 置 dead（不丢、可查）；
- 租约防多进程重复投递：多 worker 部署时各进程各有一条重投线程，靠
  next_retry_at 的原子抢占避免两进程同时向同一行外发；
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

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from xianyu_hunter.infra.db_models import NotificationOutboxRow

logger = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_BACKOFF_BASE_S = 30.0
# 抢占租约：必须大于「全部渠道一轮重试的最坏耗时」（10s×3 + 退避 3s ≈ 33s），
# 否则发送尚未结束就被别的 worker 重新抢走，反而制造重复触达。
DEFAULT_LEASE_S = 180.0

_T = NotificationOutboxRow.__table__


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def make_dedup_key(event_type: str, task_id: str | None, item_id: str | None,
                   extra: str = "") -> str:
    """固定四段冒号拼接，保留位置语义避免 a:b 与 a:: 类碰撞"""
    return f"{event_type}:{task_id or ''}:{item_id or ''}:{extra or ''}"


def make_event_dedup_key(event_type: str, task_id: str | None, item_id: str | None,
                         user_id: str | None, extra: str, timestamp: str) -> str:
    """事件级幂等键：身份四元组 + 归属用户 + 额外身份 + 发生时间。

    为什么带时间戳：旧实现只用 type/task/item，同一商品再次降价、同一任务第二次
    失败都会被判成「已入队」而永远失去崩溃补发保护（Outbox 行只有一条）。
    时间戳取 Event.timestamp（微秒级），同一 Event 实例重复 dispatch 仍会命中同
    key（幂等），不同时刻的同类事件则各有一条投递意图。
    """
    return ":".join([
        event_type or "", task_id or "", item_id or "",
        user_id or "", extra or "", timestamp or "",
    ])


class OutboxService:
    def __init__(self, engine, max_attempts: int = DEFAULT_MAX_ATTEMPTS,
                 backoff_base_s: float = DEFAULT_BACKOFF_BASE_S,
                 lease_s: float = DEFAULT_LEASE_S):
        self._engine = engine
        self._max_attempts = max_attempts
        self._backoff_base_s = backoff_base_s
        self._lease_s = max(1.0, float(lease_s))
        self._lock = threading.Lock()

    def enqueue(self, event_type: str, dedup_key: str, payload: dict[str, Any],
                user_id: str = "default", retry_after_s: float = 0.0) -> int | None:
        """落一条投递意图；重复 dedup_key 返回 None（幂等，不新建）

        retry_after_s：首次重投延迟。生产接线传「大于一次直发耗时」的值，避免
        行刚入队就被重投线程抢走、与仍在进行的首次外发并发造成重复触达；
        崩溃场景仍由该延迟 + 租约兜底恢复，只是恢复时间相应后移。

        先查后插在并发下仍可能撞唯一约束：IntegrityError 是「重复入队」的正常
        结果（返回 None、不记 warning），只有其它 DB 故障才值得告警。
        """
        try:
            due_at = _utcnow() + timedelta(seconds=max(0.0, float(retry_after_s)))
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
                    next_retry_at=due_at, created_at=_utcnow(),
                ))
                return int(res.inserted_primary_key[0])
        except IntegrityError:
            # 并发入队撞 uq_outbox_dedup_key：同一事件已被别的线程收录，幂等返回
            return None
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

    def _claim(self, row_id: int, now: datetime, lease_s: float | None = None) -> bool:
        """原子抢占一行：把 next_retry_at 推到 now+租约。

        为什么用 next_retry_at 而不是新增 sending 状态：多 worker 共享同一 SQLite
        时，谁先 UPDATE 成功谁拿到行（条件里带 next_retry_at <= now），另一个进程
        的 UPDATE rowcount=0 直接跳过；进程崩溃则租约到期后自动重新可见，
        不需要额外恢复线程。代价是崩溃后最多延迟一个租约才重发。
        """
        lease = self._lease_s if lease_s is None else max(1.0, float(lease_s))
        with self._engine.begin() as conn:
            res = conn.execute(
                _T.update()
                .where(_T.c.id == row_id, _T.c.status == "pending",
                       _T.c.next_retry_at <= now)
                .values(next_retry_at=now + timedelta(seconds=lease))
            )
            return bool(res.rowcount)

    def _terminate_dead(self, row_id: int, err: str, now: datetime) -> None:
        """不可重试的错误（如 payload 结构损坏）直接置 dead，避免毒丸阻塞整轮"""
        try:
            with self._engine.begin() as conn:
                conn.execute(_T.update().where(
                    _T.c.id == row_id, _T.c.status == "pending").values(
                    status="dead", attempts=self._max_attempts,
                    next_retry_at=now, last_error=err[:500]))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[outbox] 置 dead 失败 id={row_id}: {e}")

    def _parse_payload(self, row: Any, now: datetime, stats: dict[str, int]) -> dict[str, Any] | None:
        """解析 Outbox 行 payload；不可恢复的坏数据置 dead 并计数后返回 None。"""
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (TypeError, ValueError) as e:
            # 旧数据/被截断的 payload 永远解析不出来：留 pending 会每轮毒丸，
            # 使排在它后面的行永远轮不到。直接 dead，保留证据可人工重放。
            self._terminate_dead(row["id"], f"payload 解析失败: {e}", now)
            stats["dead"] += 1
            return None
        if not isinstance(payload, dict):
            self._terminate_dead(
                row["id"], f"payload 不是对象: {type(payload).__name__}", now)
            stats["dead"] += 1
            return None
        return payload

    def _call_send(self, send_fn: Callable[[dict[str, Any]], bool],
                   payload: dict[str, Any]) -> tuple[bool, str]:
        err = "send returned False"
        try:
            return bool(send_fn(payload)), err
        except Exception as e:  # noqa: BLE001 - 含网络断/超时
            return False, f"{type(e).__name__}: {e}"

    def _commit_attempt(self, row_id: int, ok: bool, err: str, now: datetime,
                        stats: dict[str, int]) -> None:
        with self._lock, self._engine.begin() as conn:
            cur = conn.execute(
                _T.select().where(_T.c.id == row_id).with_only_columns(
                    _T.c.status, _T.c.attempts)
            ).first()
            if cur is None or cur[0] != "pending":
                return  # 已被并发路径置终态，跳过（幂等）
            attempts = cur[1] + 1
            if ok:
                conn.execute(_T.update().where(_T.c.id == row_id).values(
                    status="sent", sent_at=_utcnow(), attempts=attempts))
                stats["sent"] += 1
                return
            values: dict[str, Any] = {"attempts": attempts, "last_error": err[:500]}
            if attempts >= self._max_attempts:
                # next_retry_at 记死亡时刻：prune 的保留期必须从「死亡」算，
                # 不能从 created_at 算（否则半年前创建、昨天才死的行会被立刻清掉）
                values["status"] = "dead"
                values["next_retry_at"] = now
                stats["dead"] += 1
            else:
                values["next_retry_at"] = now + timedelta(
                    seconds=self._backoff_base_s * (2 ** attempts))
                stats["retried"] += 1
            conn.execute(_T.update().where(_T.c.id == row_id).values(**values))

    def dispatch_pending(self, send_fn: Callable[[dict[str, Any]], bool],
                         limit: int = 50, now: datetime | None = None,
                         lease_s: float | None = None) -> dict[str, int]:
        """抢占 due 行并逐条外发。send_fn(payload)->True 成功；False/异常 → 退避重试。

        返回 {"sent": n, "retried": n, "dead": n}
        """
        now = now or _utcnow()
        stats = {"sent": 0, "retried": 0, "dead": 0}
        for row in self.due_rows(limit=limit, now=now):
            # 先抢占再外发：多 worker 并存时只有抢到租约的进程会真正发送
            if not self._claim(row["id"], now, lease_s):
                continue
            payload = self._parse_payload(row, now, stats)
            if payload is None:
                continue
            ok, err = self._call_send(send_fn, payload)
            self._commit_attempt(row["id"], ok, err, now, stats)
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
            rows = conn.execute(
                _T.select().with_only_columns(_T.c.status, func.count())
                .group_by(_T.c.status)
            ).all()
            out = {"pending": 0, "sent": 0, "dead": 0}
            for st, n in rows:
                out[st] = out.get(st, 0) + int(n)
            return out

    def prune(self, sent_days: int = 7, dead_days: int = 30,
              now: datetime | None = None) -> dict[str, int]:
        """清理已收尾行，防止接入生产后表无限膨胀

        - sent：保留 7 天（供排障追查最近一次投递）；
        - dead：自「死亡时刻」保留 30 天（长期可见的失败证据，便于人工复盘）；
          用 next_retry_at 而非 created_at：dead 置终态时会把 next_retry_at 设为
          死亡时间，否则长期 pending 后才死的行会被按创建时间误删；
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
                    _T.delete().where(_T.c.status == "dead", _T.c.next_retry_at <= dead_cut)
                ).rowcount or 0)
        except Exception as e:  # noqa: BLE001 —— 清理失败不得反噬主链路
            logger.warning(f"[outbox] prune 失败: {e}")
        return stats
