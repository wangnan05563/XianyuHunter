"""FR-17 熔断控制台（Circuit Console）

对齐 PRD 三期优化 §332 FR-17：
- 连续失败、验证码、异常登录、单任务失败阈值 —— 四类熔断触发源统一聚合；
- 触发后「暂停范围」（scope + 受影响任务/账号）可见；
- 手动解除必须填原因 + 二次确认（服务端也校验，不能只依赖前端弹窗）；
- 恢复后进入「降速期」，节流倍率线性从 0.3→1.0，`throttle()` 消费该倍率；
- 全过程审计（每一次快照读取不落审计，仅释放动作落 `circuit_console.release`）。

设计取舍：
- 不改动既有熔断器（WAFGuard/RiskGuard/BatchRefreshScheduler），只做只读聚合。
- 「降速」状态存内存（进程重启即清零）：重启意味着人工接手已充分、且
  避免与 RuntimePauseRow 冲突（该行仅承载全局三通道硬暂停，不是降速）。
- release 语义按源分派：
  consecutive_failures → WAFGuard.reset()；
  captcha_block/abnormal_login → 记录 release 事件、后续由源自身状态过期；
  global_pause → 通过 RiskGuard.apply 撤销指定阶段；
  task_failure_threshold → 清零关联 batch_refresh_runs.consecutive_failures。
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Mapping

from sqlalchemy import select, text as sa_text

CB_EVENT_TYPE = "circuit_console.release"
CB_EVENT_STAGE = "risk.pause"

RAMP_SECONDS_DEFAULT = 120.0
RAMP_FACTOR_START = 0.3  # 0.3 起步，1.0 结束

SOURCES: tuple[str, ...] = (
    "consecutive_failures",
    "captcha_block",
    "abnormal_login",
    "task_failure_threshold",
    "global_pause",
)
SOURCE_LABELS: dict[str, str] = {
    "consecutive_failures": "连续失败（WAF 熔断）",
    "captcha_block": "验证码拦截",
    "abnormal_login": "异常登录 / 账号风险",
    "task_failure_threshold": "单任务连续失败阈值",
    "global_pause": "全局运行暂停（人工触发）",
}
SOURCE_DESCRIPTIONS: dict[str, str] = {
    "consecutive_failures": "滑动窗口内连续失败达到阈值，采集/评估链路自动熔断。",
    "captcha_block": "近期出现滑块/WAF 拦截，需人工确认已处理后解除。",
    "abnormal_login": "账号 expired/disabled/cooldown 状态，需重新登录或解禁。",
    "task_failure_threshold": "某次批量刷新连续失败终止，需清零计数后重跑。",
    "global_pause": "手动触发的全局三通道暂停（采集/评估/执行）。",
}
SOURCE_SCOPES: dict[str, tuple[str, ...]] = {
    "consecutive_failures": ("collect", "evaluate"),
    "captcha_block": ("collect",),
    "abnormal_login": ("collect", "evaluate", "execute"),
    "task_failure_threshold": ("collect",),
    "global_pause": ("collect", "evaluate", "execute"),
}

_ramp_lock = threading.Lock()
_ramp_until: datetime | None = None
_ramp_seconds: float = 0.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def start_ramp(seconds: float = RAMP_SECONDS_DEFAULT) -> None:
    global _ramp_until, _ramp_seconds
    with _ramp_lock:
        _ramp_seconds = max(1.0, float(seconds))
        _ramp_until = _utcnow() + timedelta(seconds=_ramp_seconds)


def reset_ramp() -> None:
    global _ramp_until, _ramp_seconds
    with _ramp_lock:
        _ramp_until = None
        _ramp_seconds = 0.0


def current_rate_factor() -> float:
    """降速期内返回 0.3→1.0 的线性倍率；非降速期返回 1.0（全速）。

    消费方：`AntiDetect.throttle()` 将请求间隔除以本倍率（<1 即拉长间隔）。
    """
    with _ramp_lock:
        if _ramp_until is None or _ramp_seconds <= 0:
            return 1.0
        now = _utcnow()
        if now >= _ramp_until:
            return 1.0
        remaining = (_ramp_until - now).total_seconds()
        progress = 1.0 - (remaining / _ramp_seconds)
        return round(RAMP_FACTOR_START + (1.0 - RAMP_FACTOR_START) * progress, 3)


def ramp_status() -> dict[str, Any]:
    with _ramp_lock:
        if _ramp_until is None:
            return {"in_ramp": False, "remaining_sec": 0.0, "rate_factor": 1.0}
        now = _utcnow()
        remaining = max(0.0, (_ramp_until - now).total_seconds())
    return {
        "in_ramp": remaining > 0,
        "remaining_sec": round(remaining, 1),
        "rate_factor": current_rate_factor(),
    }


# ---------------------------------------------------------------------------
# 采集快照
# ---------------------------------------------------------------------------

def _iter_recent_events(repo, etype_prefix: str, window_min: int = 15) -> list[dict]:
    """按事件类型前缀 + 时间窗过滤（避免依赖 list_events_by_type 的精确匹配）。"""
    since = _utcnow() - timedelta(minutes=window_min)
    sql = (
        "SELECT type, level, user_id, message, created_at FROM events "
        "WHERE type LIKE :prefix AND level IN ('error','warning') AND created_at >= :since "
        "ORDER BY created_at DESC LIMIT 50"
    )
    try:
        with repo.engine.connect() as conn:
            rows = conn.execute(sa_text(sql), {"prefix": f"{etype_prefix}%", "since": since}).mappings().all()
        return [dict(r) for r in rows]
    except Exception:
        return []


def _default_iso(v: Any) -> str | None:
    if isinstance(v, datetime):
        return v.isoformat()
    return str(v) if v else None


def _source_entry(key: str, *, triggered: bool, scopes: list[str],
                  affected_task_ids: list[str], affected_user_ids: list[str],
                  detail: dict[str, Any]) -> dict[str, Any]:
    """构造单个熔断源的标准上报条目（五类源字段结构一致）。"""
    return {
        "key": key,
        "label": SOURCE_LABELS[key],
        "description": SOURCE_DESCRIPTIONS[key],
        "triggered": triggered,
        "scopes": list(SOURCE_SCOPES[key]) if scopes is None else scopes,
        "affected_task_ids": affected_task_ids,
        "affected_user_ids": affected_user_ids,
        "detail": detail,
        "released_at": None,
        "requires_confirm": True,
    }


def _waf_source(waf_guard: Any) -> dict[str, Any]:
    paused = bool(getattr(waf_guard, "is_paused", lambda: False)())
    return _source_entry(
        "consecutive_failures",
        triggered=paused,
        scopes=list(SOURCE_SCOPES["consecutive_failures"]),
        affected_task_ids=[],
        affected_user_ids=[],
        detail={
            "failure_count": int(getattr(waf_guard, "current_failure_count", 0) or 0),
            "threshold": int(getattr(waf_guard, "threshold", 0) or 0),
            "window_sec": int(getattr(waf_guard, "window_sec", 0) or 0),
        },
    )


def _captcha_source(repo: Any, captcha_window_min: int, iso: Callable[[Any], str | None]) -> dict[str, Any]:
    events = _iter_recent_events(repo, "captcha.", window_min=captcha_window_min) + \
        _iter_recent_events(repo, "waf.blocked", window_min=captcha_window_min)
    latest = events[0] if events else {}
    return _source_entry(
        "captcha_block",
        triggered=bool(events),
        scopes=list(SOURCE_SCOPES["captcha_block"]),
        affected_task_ids=[],
        affected_user_ids=sorted({e.get("user_id") for e in events if e.get("user_id")}),
        detail={
            "recent_count": len(events),
            "window_min": captcha_window_min,
            "latest_at": iso(latest.get("created_at")) if events else None,
            "latest_message": (latest.get("message") or "")[:120] if events else "",
        },
    )


def _abnormal_login_source(repo: Any) -> dict[str, Any]:
    try:
        with repo.engine.connect() as conn:
            risky = conn.execute(sa_text(
                "SELECT user_id, status FROM users WHERE status IN ('expired','disabled','cooldown')"
            )).mappings().all()
    except Exception:
        risky = []
    return _source_entry(
        "abnormal_login",
        triggered=bool(risky),
        scopes=list(SOURCE_SCOPES["abnormal_login"]),
        affected_task_ids=[],
        affected_user_ids=[r["user_id"] for r in risky],
        detail={
            "users": [{"user_id": r["user_id"], "status": r["status"]} for r in risky],
        },
    )


def _task_failure_source(repo: Any, threshold: int, iso: Callable[[Any], str | None]) -> dict[str, Any]:
    try:
        with repo.engine.connect() as conn:
            failed_runs = conn.execute(sa_text(
                "SELECT id, task_id, consecutive_failures, completed_at FROM batch_refresh_history "
                "WHERE status='failed' AND consecutive_failures >= :threshold "
                "ORDER BY completed_at DESC LIMIT 20"
            ), {"threshold": threshold}).mappings().all()
    except Exception:
        failed_runs = []
    return _source_entry(
        "task_failure_threshold",
        triggered=bool(failed_runs),
        scopes=list(SOURCE_SCOPES["task_failure_threshold"]),
        affected_task_ids=[str(r["task_id"]) for r in failed_runs],
        affected_user_ids=[],
        detail={
            "threshold": threshold,
            "runs": [
                {
                    "id": str(r["id"]),
                    "task_id": str(r["task_id"]),
                    "name": f"batch-{r['task_id']}",
                    "consecutive_failures": r["consecutive_failures"],
                    "completed_at": iso(r.get("completed_at")),
                }
                for r in failed_runs
            ],
        },
    )


def _global_pause_source(risk_guard: Any) -> dict[str, Any]:
    status = risk_guard.status() if risk_guard is not None else {"any_paused": False, "paused_scopes": []}
    return _source_entry(
        "global_pause",
        triggered=bool(status.get("any_paused")),
        scopes=list(status.get("paused_scopes") or []),
        affected_task_ids=[],
        affected_user_ids=[],
        detail=status,
    )


def collect_snapshot(
    repo: Any,
    *,
    waf_guard: Any = None,
    risk_guard: Any = None,
    task_failure_threshold: int = 3,
    captcha_window_min: int = 15,
    iso: Callable[[Any], str | None] = _default_iso,
) -> dict[str, Any]:
    """聚合五类熔断源当前状态。"""
    sources = [
        _waf_source(waf_guard),
        _captcha_source(repo, captcha_window_min, iso),
        _abnormal_login_source(repo),
        _task_failure_source(repo, task_failure_threshold, iso),
        _global_pause_source(risk_guard),
    ]
    triggered = [s for s in sources if s["triggered"]]
    all_scopes: set[str] = set()
    for s in triggered:
        all_scopes.update(s["scopes"])
    ramp = ramp_status()
    if triggered:
        overall = "open"
    elif ramp["in_ramp"]:
        overall = "ramp"
    else:
        overall = "closed"
    return {
        "overall": overall,
        "triggered_count": len(triggered),
        "affected_scopes": sorted(all_scopes),
        "sources": sources,
        "ramp": ramp,
        "generated_at": _utcnow().isoformat(timespec="seconds"),
    }


# ---------------------------------------------------------------------------
# 解除
# ---------------------------------------------------------------------------

class ReleaseError(ValueError):
    pass


def _release_source(
    repo: Any, source: str, raw_reason: str, *,
    by: str, waf_guard: Any, risk_guard: Any,
) -> list[str]:
    """执行单个熔断源的解除动作，返回动作清单（供审计）。"""
    actions: list[str] = []
    try:
        if source == "consecutive_failures":
            if waf_guard is None:
                raise ReleaseError("未接入 WAF 熔断器，无法自动解除")
            waf_guard.reset()
            actions.append("waf.reset")
        elif source == "global_pause":
            if risk_guard is None:
                raise ReleaseError("未接入 RiskGuard，无法自动解除")
            paused = list(risk_guard.status().get("paused_scopes") or [])
            if not paused:
                actions.append("noop:already_resumed")
            else:
                changes = [{"scope": s, "paused": False} for s in paused]
                risk_guard.apply(changes, reason=f"[熔断解除] {raw_reason}", by=by)
                actions.append(f"risk.resume:{','.join(paused)}")
        elif source == "task_failure_threshold":
            with repo.engine.begin() as conn:
                conn.execute(sa_text(
                    "UPDATE batch_refresh_history SET consecutive_failures=0 "
                    "WHERE status='failed' AND consecutive_failures>=3"
                ))
            actions.append("batch_refresh_history.failures_cleared")
        elif source in ("captcha_block", "abnormal_login"):
            # 观察型熔断：由源状态过期自然解除；这里仅落审计。
            actions.append("ack_only")
    except ReleaseError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ReleaseError(f"解除动作执行失败：{exc}") from exc
    return actions


def _save_release_audit(
    repo: Any, source: str, raw_reason: str, by: str,
    actions: list[str], ramp_seconds: float,
) -> int:
    """写入解除审计事件，失败不阻断（返回实际写入条数）。"""
    audit_payload = {
        "source": source,
        "reason": raw_reason,
        "by": by,
        "actions": actions,
        "ramp_seconds": ramp_seconds,
    }
    try:
        repo.save_event({
            "type": CB_EVENT_TYPE,
            "stage": CB_EVENT_STAGE,
            "level": "info",
            "message": f"熔断解除：{SOURCE_LABELS[source]}（{raw_reason}）",
            "payload": json.dumps(audit_payload, ensure_ascii=False),
        })
    except Exception:  # noqa: BLE001
        return 0
    return 1


def release(
    repo: Any,
    source: str,
    reason: str,
    *,
    confirm: bool,
    by: str = "manual",
    waf_guard: Any = None,
    risk_guard: Any = None,
    ramp_seconds: float = RAMP_SECONDS_DEFAULT,
) -> dict[str, Any]:
    """解除一个熔断源；未 confirm 返回 confirmation_required，不进入 ramp。"""
    if source not in SOURCES:
        raise ReleaseError(f"未知熔断源: {source}")
    raw_reason = (reason or "").strip()
    if not raw_reason:
        raise ReleaseError("解除熔断必须填写原因")
    if not confirm:
        return {
            "status": "confirmation_required",
            "requires_confirmation": True,
            "message": "解除熔断需要二次确认，请勾选后再次提交。",
            "source": source,
            "audit_entries": 0,
        }
    actions = _release_source(
        repo, source, raw_reason, by=by, waf_guard=waf_guard, risk_guard=risk_guard,
    )
    start_ramp(ramp_seconds)
    audit_entries = _save_release_audit(repo, source, raw_reason, by, actions, ramp_seconds)
    return {
        "status": "released",
        "requires_confirmation": False,
        "source": source,
        "actions": actions,
        "ramp": ramp_status(),
        "audit_entries": audit_entries,
    }


def history(repo: Any, limit: int = 30) -> list[dict[str, Any]]:
    try:
        with repo.engine.connect() as conn:
            rows = conn.execute(sa_text(
                "SELECT id, type, stage, level, user_id, message, payload, created_at "
                "FROM events WHERE type=:t ORDER BY created_at DESC LIMIT :limit"
            ), {"t": CB_EVENT_TYPE, "limit": max(1, min(limit, 200))}).mappings().all()
    except Exception:
        return []
    out = []
    for r in rows:
        try:
            payload = json.loads(r["payload"]) if r["payload"] else {}
        except Exception:
            payload = {"_raw": r["payload"]}
        out.append({
            "id": r["id"],
            "source": payload.get("source"),
            "reason": payload.get("reason"),
            "by": payload.get("by"),
            "actions": payload.get("actions") or [],
            "ramp_seconds": payload.get("ramp_seconds"),
            "message": r["message"],
            "created_at": r["created_at"].isoformat() if isinstance(r["created_at"], datetime) else str(r["created_at"]),
        })
    return out
