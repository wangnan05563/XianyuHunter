"""全局运行暂停（FR-05）

为什么独立于任务级 pause：
- 任务级 pause 只影响单个任务，换账号/换任务就绕过；
- FR-05 要求采集、评估、执行三条链路能分别暂停，且顶栏、账号页、任务页
  看到同一份状态，恢复还要二次确认；
- 已提交的平台订单不允许被“伪装取消”，所以执行暂停只阻止新下单，不改历史订单。

设计取舍：
- 状态落 SQLite 单例表，进程重启后仍然生效；
- 读取有 1 秒 TTL 缓存，Worker/Buyer 每次运行都能拿到近似实时状态，
  又不会在批量循环里对每个商品都查一次库；
- 写操作单事务 upsert，并逐阶段写 risk.paused / risk.resumed 审计事件。
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from xianyu_hunter.domain.events import EventType
from xianyu_hunter.domain.notification import NotificationCategory
from xianyu_hunter.infra.db_models import RuntimePauseRow
from xianyu_hunter.infra.logger import get_logger

logger = get_logger()

RISK_SCOPES: tuple[str, ...] = ("collect", "evaluate", "execute")
SCOPE_LABELS: dict[str, str] = {
    "collect": "采集",
    "evaluate": "评估",
    "execute": "执行",
}
SCOPE_DESCRIPTIONS: dict[str, str] = {
    "collect": "停止发起新的搜索/采集请求；已进入队列的页面不会被继续抓取。",
    "evaluate": "停止新的详情抓取与 AI 评估；搜索到的新条目本轮不落库。",
    "execute": "停止新的下单/出价；已经提交到平台的订单保持原状态，不会被取消或改写。",
}


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    try:
        # SQLite 会丢掉时区；这些时间由 _utcnow 写入，补回 UTC 让前端能正确转本地时区。
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat(timespec="seconds")
    except AttributeError:
        return str(value)


@dataclass(frozen=True)
class PauseChange:
    scope: str
    paused: bool


class RiskGuard:
    """全局三通道暂停状态的读写入口。"""

    def __init__(
        self,
        repo: Any = None,
        event_bus: Any = None,
        cache_seconds: float = 1.0,
    ) -> None:
        self.repo = repo
        self.event_bus = event_bus
        self.cache_seconds = max(0.0, float(cache_seconds))
        self._cache: tuple[float, dict[str, bool]] | None = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    def _load_rows(self) -> dict[str, Mapping[str, Any]]:
        if self.repo is None:
            return {}
        with self.repo.engine.connect() as conn:
            rows = conn.execute(select(RuntimePauseRow.__table__)).mappings().all()
        return {str(row["scope"]): row for row in rows}

    def _load_flags(self) -> dict[str, bool]:
        try:
            rows = self._load_rows()
        except Exception as exc:  # noqa: BLE001 - 状态读取失败不应直接打断采集/下单
            logger.warning(f"[risk_guard] 读取全局暂停状态失败，按未暂停继续: {exc}")
            return dict.fromkeys(RISK_SCOPES, False)
        return {scope: bool(rows.get(scope, {}).get("paused", False)) for scope in RISK_SCOPES}

    def _flags(self) -> dict[str, bool]:
        now = time.monotonic()
        with self._lock:
            if self._cache is not None and now - self._cache[0] <= self.cache_seconds:
                return dict(self._cache[1])
        flags = self._load_flags()
        with self._lock:
            self._cache = (now, dict(flags))
        return flags

    def invalidate_cache(self) -> None:
        with self._lock:
            self._cache = None

    def is_paused(self, scope: str) -> bool:
        if scope not in RISK_SCOPES:
            raise ValueError(f"未知暂停阶段: {scope}")
        return bool(self._flags().get(scope, False))

    def paused_reason(self, scope: str) -> str:
        if scope not in RISK_SCOPES:
            raise ValueError(f"未知暂停阶段: {scope}")
        try:
            row = self._load_rows().get(scope, {})
        except Exception:
            return ""
        return str(row.get("reason") or "")

    def status(self) -> dict[str, Any]:
        try:
            rows = self._load_rows()
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[risk_guard] 读取全局暂停状态失败: {exc}")
            rows = {}
        scopes = []
        latest = None
        for scope in RISK_SCOPES:
            row = rows.get(scope, {})
            updated_at = row.get("updated_at")
            scopes.append(
                {
                    "scope": scope,
                    "label": SCOPE_LABELS[scope],
                    "paused": bool(row.get("paused", False)),
                    "reason": str(row.get("reason") or ""),
                    "updated_at": _iso(updated_at),
                    "updated_by": str(row.get("updated_by") or ""),
                }
            )
            if updated_at is not None:
                try:
                    stamp = updated_at.replace(tzinfo=timezone.utc).timestamp()
                    latest = max(latest, stamp) if latest is not None else stamp
                except Exception:
                    pass
        paused_scopes = [item["scope"] for item in scopes if item["paused"]]
        labels = [item["label"] for item in scopes if item["paused"]]
        if paused_scopes:
            summary = "全局已暂停：" + "、".join(labels)
        else:
            summary = "全局运行正常"
        return {
            "scopes": scopes,
            "paused_scopes": paused_scopes,
            "any_paused": bool(paused_scopes),
            "summary": summary,
            "revision": int(latest * 1_000_000) if latest is not None else 0,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    # ------------------------------------------------------------------
    # 写入
    # ------------------------------------------------------------------
    def _persist_pauses(self, normalized: list[PauseChange], reason_text: str,
                        by: str, now: datetime) -> None:
        with self.repo.engine.begin() as conn:
            for change in normalized:
                stmt = sqlite_insert(RuntimePauseRow.__table__).values(
                    scope=change.scope, paused=bool(change.paused),
                    reason=reason_text, updated_by=by, updated_at=now,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=["scope"],
                    set_={
                        "paused": bool(change.paused), "reason": reason_text,
                        "updated_by": by, "updated_at": now,
                    },
                )
                conn.execute(stmt)

    def _audit_pause_change(self, change: PauseChange, reason_text: str,
                            by: str, now: datetime) -> int:
        """写入单条暂停/恢复审计事件与站内告警，失败只告警；返回审计条数。"""
        event_type = EventType.RISK_PAUSED if change.paused else EventType.RISK_RESUMED
        label = SCOPE_LABELS[change.scope]
        message = (
            f"全局{label}已暂停：{reason_text}"
            if change.paused
            else f"全局{label}已恢复：{reason_text}"
        )
        audit_entries = 0
        try:
            self.repo.save_event({
                "type": event_type,
                "stage": "risk.pause",
                "level": "warning" if change.paused else "info",
                "message": message,
                "payload": json.dumps({
                    "scope": change.scope, "paused": change.paused,
                    "reason": reason_text, "by": by,
                }, ensure_ascii=False),
            })
            audit_entries = 1
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[risk_guard] 写全局暂停审计失败 scope={change.scope}: {exc}")
        if change.paused:
            self._notify_pause(change, label, reason_text, by, now)
        return audit_entries

    def _notify_pause(self, change: PauseChange, label: str,
                      reason_text: str, by: str, now: datetime) -> None:
        """T06866（FR-17 派生）：events 留痕之外同步推一条通知中心 warning。
        只推暂停方向（恢复是解除动作，不告警）；dedup 按 scope+小时桶刷新不堆积。
        """
        try:
            self.repo.add_notification(
                level="warn",
                category=NotificationCategory.SYSTEM.value,
                title=f"全局{label}已暂停",
                message=(
                    f"触发源：全局运行暂停（操作者 {by}）；原因：{reason_text}。"
                    f"影响：{SCOPE_DESCRIPTIONS[change.scope]}"
                    "解除入口：反爬页阶段控制（或账号与风控页）。"
                ),
                link="/anticrawl",
                dedup_key=f"risk_pause:{change.scope}:{now.strftime('%Y%m%d_%H')}",
                reset_read=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[risk_guard] 全局暂停通知推送失败 scope={change.scope}: {exc}")

    def apply(
        self,
        changes: Iterable[PauseChange | Mapping[str, Any] | tuple[str, bool]],
        reason: str,
        by: str = "manual",
    ) -> dict[str, Any]:
        normalized = _normalize_changes(changes)
        if not normalized:
            raise ValueError("至少需要一个暂停阶段")
        raw_reason = (reason or "").strip()
        if any(change.paused for change in normalized) and not raw_reason:
            raise ValueError("暂停必须填写原因")
        reason_text = raw_reason or "手动恢复全局运行"
        if self.repo is None:
            raise RuntimeError("RiskGuard 未绑定 Repository")

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        self._persist_pauses(normalized, reason_text, by, now)
        self.invalidate_cache()
        audit_entries = sum(
            self._audit_pause_change(change, reason_text, by, now)
            for change in normalized
        )
        return {
            "status": self.status(),
            "changes": [{"scope": c.scope, "paused": c.paused} for c in normalized],
            "audit_entries": audit_entries,
        }


def _normalize_changes(
    changes: Iterable[PauseChange | Mapping[str, Any] | tuple[str, bool]],
) -> list[PauseChange]:
    result: list[PauseChange] = []
    seen: set[str] = set()
    for item in changes:
        if isinstance(item, PauseChange):
            scope, paused = item.scope, item.paused
        elif isinstance(item, Mapping):
            scope, paused = item.get("scope"), item.get("paused")
        else:
            scope, paused = item
        if scope not in RISK_SCOPES:
            raise ValueError(f"未知暂停阶段: {scope}")
        if scope in seen:
            raise ValueError(f"重复的暂停阶段: {scope}")
        seen.add(scope)
        result.append(PauseChange(scope=str(scope), paused=bool(paused)))
    return result
