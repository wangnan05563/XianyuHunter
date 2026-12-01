"""熔断类触发点的统一告警推送（T06866，FR-17 派生）

背景：三处熔断/全局暂停触发点（WAFGuard 达阈、RiskGuard 全局暂停、
批量刷新连续失败熔断）此前只写 logger 或只写 events 审计，用户必须主动
打开反爬页才知道系统停了。本模块把「events 留痕 + 通知中心一条 warning」
收敛为单一入口：

- 通知复用 T06793 引擎同款 `add_notification` 去重（同 dedup_key 只刷新
  不堆积），分类走 domain 枚举 `NotificationCategory.SYSTEM`——与 T06883
  钉死的写入方集合 {order, auth, price, system} 一致，不新增分类；
- 文案固定三段：触发源 / 影响范围 / 解除入口，深链统一指向
  CircuitConsole 所在反爬页 `/anticrawl`；
- 推送失败绝不影响业务主流程（两处写库各自 try/except，只降级为日志）。

不 import container：container.py 构建期会引用本模块，反向依赖会成环。
"""
from __future__ import annotations

import json
from enum import Enum
from typing import Any

from loguru import logger

from xianyu_hunter.domain.notification import NotificationCategory

# 熔断类触发点的深链统一指向反爬页 CircuitConsole（WAF 重置/阶段控制都在该页）
CIRCUIT_CONSOLE_LINK = "/anticrawl"


def push_circuit_alert(
    repo: Any,
    *,
    event_type: str,
    stage: str,
    title: str,
    message: str,
    dedup_key: str,
    payload: dict | None = None,
    link: str = CIRCUIT_CONSOLE_LINK,
    task_id: int | str | None = None,
) -> None:
    """向 events 写一条 warning 留痕，并向通知中心推一条同口径 warning

    调用方负责 dedup_key 的分桶口径（建议 `源:标识:小时桶`），
    同一熔断在桶内重复触发只刷新既有通知、不轰炸通知中心。
    """
    event: dict[str, Any] = {
        # EventType 是 str-Enum：直接传会被驱动按 str 子类落库为字面值，
        # 但 str(EventType.X) 在部分 Python 版本得到 "EventType.X"，所以只取 .value
        "type": event_type.value if isinstance(event_type, Enum) else str(event_type),
        "stage": stage,
        "level": "warning",
        "message": message,
    }
    if payload is not None:
        event["payload"] = json.dumps(payload, ensure_ascii=False)
    if task_id is not None:
        # save_event 会按 task_id 反查归属用户（T02801 口径），通知归属与之对齐
        event["task_id"] = task_id
    user_id: str | None = None
    try:
        repo.save_event(event)
        user_id = event.get("user_id")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[circuit_alert] events 留痕失败 type={event_type}: {exc}")
    try:
        repo.add_notification(
            level="warn",
            category=NotificationCategory.SYSTEM.value,
            title=title,
            message=message,
            link=link,
            dedup_key=dedup_key,
            reset_read=True,
            user_id=user_id or "default",
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[circuit_alert] 通知中心推送失败 dedup={dedup_key}: {exc}")
