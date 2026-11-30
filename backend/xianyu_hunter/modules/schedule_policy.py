"""任务调度策略：确定性抖动、UTC 免打扰与下次运行时间。"""
from __future__ import annotations

import hashlib
from datetime import datetime, time, timedelta, timezone
from typing import Any

from xianyu_hunter.modules.cron_utils import next_run_time, validate_cron


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_clock(value: str | None) -> time | None:
    if not value:
        return None
    return time.fromisoformat(value)


def _in_quiet_hours(candidate: datetime, start: time | None, end: time | None) -> bool:
    if start is None or end is None or start == end:
        return False
    current = candidate.time()
    if start < end:
        return start <= current < end
    return current >= start or current < end


def _quiet_end(candidate: datetime, start: time | None, end: time | None) -> datetime:
    if end is None:
        return candidate
    boundary = datetime.combine(candidate.date(), end, tzinfo=timezone.utc)
    if start is not None and start > end and candidate.time() >= start:
        boundary += timedelta(days=1)
    return boundary


def compute_next_run(
    task: dict[str, Any] | Any,
    from_time: datetime | None = None,
    *,
    min_interval_seconds: float = 10.0,
) -> datetime:
    """返回与调度器共享的精确下次运行时间（UTC）。

    抖动由任务 ID 和名义触发时刻确定，避免列表预览与真实执行各算一次随机值。
    免打扰窗口同样按 UTC 解释，与 Cron 工具保持一致；跨午夜窗口受支持。
    """
    now = _utc(from_time or datetime.now(timezone.utc))
    get = task.get if isinstance(task, dict) else lambda key, default=None: getattr(task, key, default)
    cron_expr = get("cron") if get("use_cron") else None
    interval = float(get("interval_seconds") or 60.0)
    if cron_expr and validate_cron(cron_expr):
        nominal = next_run_time(cron_expr, now)
        if (nominal - now).total_seconds() < min_interval_seconds:
            nominal = now + timedelta(seconds=min_interval_seconds)
    else:
        nominal = now + timedelta(seconds=interval)

    jitter = max(0, int(get("jitter_seconds") or 0))
    if jitter:
        seed = f"{get('id', '')}:{nominal.isoformat()}".encode()
        offset = int.from_bytes(hashlib.sha256(seed).digest()[:8], "big") % (jitter + 1)
        nominal += timedelta(seconds=offset)

    start = _parse_clock(get("quiet_hours_start"))
    end = _parse_clock(get("quiet_hours_end"))
    if _in_quiet_hours(nominal, start, end):
        nominal = _quiet_end(nominal, start, end)
    return nominal
