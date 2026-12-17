"""降价检测与即时提醒（PRD FR-F1-3 / FR-F1-4，REQ-008/009）

检测规则（FR-F1-3）：新快照价 < 该商品此前最低价 × (1 - 阈值) 即触发降价事件。
阈值优先取任务-商品覆盖，其次取任务 price_config.price_drop_threshold，默认 0%。

通知三路（FR-F1-4）：
1. 事件时间线：repo.save_event（stage=price_drop）
2. 站内通知：repo.add_notification（category=NotificationCategory.PRICE）
3. 8 渠道推送：EventBus 发布 PRICE_DROPPED → NotifierHub fan-out（免打扰降级由 hub 处理）

FR-08 验收口径：同一商品同一轮只发一条；一轮多个商品分别通知，不再合并为汇总。
检测时序必须在写入新快照【之前】取旧最低价，否则新价入表后基线已被更新。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any
from urllib.parse import urlencode

from xianyu_hunter.domain.events import Event, EventType
from xianyu_hunter.domain.notification import NotificationCategory
from xianyu_hunter.infra.logger import get_logger
from xianyu_hunter.infra.repository import Repository

logger = get_logger()

# 默认降价阈值：任何跌破历史最低的新价都触发（PRD 默认 0%）
DEFAULT_DROP_THRESHOLD = 0.0

_BENCHMARK_FIELDS = (
    "tier",
    "label",
    "median_price",
    "p25_price",
    "p75_price",
    "sample_count",
    "current_percentile",
    "confidence",
    "updated_at",
    "insufficient_reason",
)


def _valid_threshold(value: Any) -> float | None:
    """把配置值收敛为合法阈值；非法值返回 None。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    threshold = float(value)
    return threshold if 0 <= threshold < 1 else None


def _task_price_config(
    repo: Repository,
    task_id: str | None,
    user_id: str | None = None,
) -> dict:
    if not task_id:
        return {}
    task = repo.get_task(task_id, user_id=user_id)
    if not task:
        return {}
    raw = task.get("price_config")
    try:
        cfg = json.loads(raw) if isinstance(raw, str) and raw.strip() else (raw or {})
    except (TypeError, ValueError):
        return {}
    return cfg if isinstance(cfg, dict) else {}


def get_task_drop_threshold(
    repo: Repository,
    task_id: str | None,
    user_id: str | None = None,
) -> float | None:
    """返回任务级已配置阈值；未配置或非法时返回 None。"""
    cfg = _task_price_config(repo, task_id, user_id)
    return _valid_threshold(cfg.get("price_drop_threshold"))


def get_drop_threshold(
    repo: Repository,
    task_id: str | None,
    item_id: str | None = None,
    user_id: str | None = None,
) -> float:
    """解析有效阈值：商品覆盖 > 任务配置 > 默认 0%。"""
    if task_id and item_id:
        link = repo.get_item_task_link(task_id, item_id, user_id=user_id)
        item_threshold = _valid_threshold((link or {}).get("price_drop_threshold"))
        if item_threshold is not None:
            return item_threshold
    task_threshold = get_task_drop_threshold(repo, task_id, user_id=user_id)
    return task_threshold if task_threshold is not None else DEFAULT_DROP_THRESHOLD


def _threshold_map(
    repo: Repository,
    task_id: str | None,
    item_ids: list[str],
    user_id: str | None,
) -> dict[str, float]:
    task_threshold = get_task_drop_threshold(repo, task_id, user_id=user_id)
    default = task_threshold if task_threshold is not None else DEFAULT_DROP_THRESHOLD
    if not task_id:
        return dict.fromkeys(item_ids, default)
    overrides = repo.get_item_price_drop_thresholds(task_id, item_ids, user_id=user_id)
    return {
        item_id: _valid_threshold(overrides.get(item_id))
        if _valid_threshold(overrides.get(item_id)) is not None
        else default
        for item_id in item_ids
    }


def _deep_links(item_id: str, task_id: str | None) -> tuple[str, str]:
    params: list[tuple[str, str]] = []
    if task_id:
        params.append(("task", task_id))
    params.extend((("focus", item_id), ("days", "30")))
    evidence_link = f"/items?{urlencode(params)}"
    return evidence_link, f"{evidence_link}&alert=1"


def _empty_benchmark(reason: str) -> dict[str, Any]:
    return {
        "tier": "unavailable",
        "label": "暂无市场基准",
        "median_price": None,
        "p25_price": None,
        "p75_price": None,
        "sample_count": 0,
        "current_percentile": None,
        "confidence": None,
        "updated_at": None,
        "insufficient_reason": reason,
    }


def _build_benchmark(
    repo: Repository,
    item_id: str,
    task_id: str | None,
    user_id: str | None,
) -> dict[str, Any]:
    """复用价格情报服务的 30 天基准，失败时返回明确的降级结构。"""
    try:
        from xianyu_hunter.modules.price_intelligence import PriceIntelligenceService

        task = repo.get_task(task_id, user_id=user_id) if task_id else None
        result = PriceIntelligenceService(repo).build(
            item_id,
            days=30,
            user_id=user_id,
            task=task,
        )
        benchmark = result.get("benchmark") or {}
        compact = {field: benchmark.get(field) for field in _BENCHMARK_FIELDS}
        if not compact.get("tier"):
            return _empty_benchmark("市场基准暂不可用，已降级为历史低价判断。")
        return compact
    except Exception as exc:  # noqa: BLE001 - 基准失败不能阻断降价通知
        logger.warning(f"[price-watch] 市场基准构建失败 item={item_id}: {exc}")
        return _empty_benchmark("市场基准暂不可用，已降级为历史低价判断。")


def _drop_dedup_key(info: dict[str, Any]) -> str:
    item_id = info["item_id"]
    run_id = str(info.get("run_id") or "").strip()
    if run_id:
        return f"price_drop:{item_id}:{run_id}"
    # 无轮次 ID 时用来源 + 原最低价 + 新价生成稳定指纹，避免仅按新价去重
    # 导致历史同价通知被后续事件更新。
    raw = f"{info.get('source', '')}:{info['prev_min_price']:.2f}:{info['new_price']:.2f}"
    fingerprint = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"price_drop:{item_id}:{fingerprint}"


def _notification_exists(repo: Repository, dedup_key: str, user_id: str | None) -> bool:
    getter = getattr(repo, "get_notification_by_dedup", None)
    if not callable(getter):
        return False
    try:
        return getter(dedup_key, user_id=user_id or "default") is not None
    except Exception as exc:  # noqa: BLE001 - 去重检查失败不应阻断通知
        logger.debug(f"[price-watch] 通知去重检查失败，按未存在处理: {exc}")
        return False


def _build_drop_info(
    repo: Repository,
    item_id: str,
    price: float,
    prev_min: float,
    threshold: float,
    source: str,
    task_id: str | None,
    user_id: str | None,
    run_id: str | None,
    title: str = "",
) -> dict[str, Any]:
    drop_pct = (prev_min - price) / prev_min if prev_min > 0 else 0.0
    item = repo.get_item(item_id, user_id=user_id) or {}
    item_title = item.get("title") or title
    deep_link, adjust_link = _deep_links(item_id, task_id)
    return {
        "item_id": item_id,
        "item_title": item_title,
        "new_price": float(price),
        "prev_min_price": float(prev_min),
        "drop_pct": round(drop_pct, 4),
        "threshold": float(threshold),
        "source": source,
        "task_id": task_id or "",
        "run_id": run_id or None,
        "deep_link": deep_link,
        "adjust_link": adjust_link,
        "benchmark": _build_benchmark(repo, item_id, task_id, user_id),
    }


def observe_price(
    repo: Repository,
    bus,
    item_id: str,
    price: float,
    source: str,
    *,
    task_id: str | None = None,
    user_id: str | None = None,
    run_id: str | None = None,
) -> dict | None:
    """写价格快照并检测降价，触发时发出三路通知。

    时序：先取旧最低价（写入前）→ 写快照（同值去重）→ 比较检测。
    """
    if (
        not item_id
        or isinstance(price, bool)
        or not isinstance(price, (int, float))
        or price <= 0
    ):
        return None
    prev_min = repo.get_min_price(item_id, user_id=user_id)
    written = repo.record_price_snapshot(item_id, float(price), source, user_id=user_id)
    if not written or prev_min is None:
        return None

    threshold = get_drop_threshold(repo, task_id, item_id=item_id, user_id=user_id)
    # 严格小于阈值线才触发；容差 1e-9 抵御浮点误差。
    if float(price) >= prev_min * (1 - threshold) - 1e-9:
        return None

    info = _build_drop_info(
        repo,
        item_id,
        float(price),
        float(prev_min),
        threshold,
        source,
        task_id,
        user_id,
        run_id,
    )
    _emit_drop_notifications(repo, bus, info, user_id=user_id)
    return info


def observe_prices(
    repo: Repository,
    bus,
    items: list[dict],
    source: str,
    *,
    task_id: str | None = None,
    user_id: str | None = None,
    suppress_notify: bool = False,
    run_id: str | None = None,
) -> list[dict]:
    """批量观察：同商品同轮保留最低价，逐商品发送降价通知。"""
    candidates = _collect_candidates(items)
    if not candidates:
        return []
    thresholds = _threshold_map(repo, task_id, [c["id"] for c in candidates], user_id)
    # 旧最低价 map（写入前取，保持检测基线不被本批污染）
    prev_mins = {cid: repo.get_min_price(cid, user_id=user_id) for cid, _ in _candidate_pairs(candidates)}
    repo.record_price_snapshots(
        [{"id": c["id"], "price": c["price"]} for c in candidates],
        source,
        user_id=user_id,
    )

    drops: list[dict] = []
    for candidate in candidates:
        cid = candidate["id"]
        prev_min = prev_mins.get(cid)
        if prev_min is None:
            continue
        threshold = thresholds[cid]
        price = candidate["price"]
        if price >= prev_min * (1 - threshold) - 1e-9:
            continue
        drops.append(_build_drop_info(
            repo,
            cid,
            price,
            float(prev_min),
            threshold,
            source,
            task_id,
            user_id,
            run_id,
            title=candidate.get("title") or "",
        ))

    if drops and not suppress_notify:
        cold_start = all(prev_mins.get(cid) is None for cid, _ in _candidate_pairs(candidates))
        if cold_start:
            logger.info(f"[price-watch] 首轮全量建快照（{len(candidates)} 个商品），抑制降价通知")
        else:
            for drop in drops:
                _emit_drop_notifications(repo, bus, drop, user_id=user_id)
    return drops


def _candidate_pairs(candidates: list[dict]) -> list[tuple[str, float]]:
    return [(candidate["id"], candidate["price"]) for candidate in candidates]


def _collect_candidates(items: list[dict]) -> list[dict]:
    """按 item_id 去重；同 ID 同轮仅保留最低价。"""
    by_id: dict[str, dict] = {}
    for item in items:
        item_id = str(item.get("id") or "").strip()
        price = item.get("price")
        if (
            not item_id
            or isinstance(price, bool)
            or not isinstance(price, (int, float))
            or price <= 0
        ):
            continue
        title = str(item.get("title") or "")
        current = by_id.get(item_id)
        if current is None or float(price) < current["price"]:
            by_id[item_id] = {"id": item_id, "price": float(price), "title": title}
        elif not current.get("title") and title:
            current["title"] = title
    return list(by_id.values())


def _benchmark_text(benchmark: dict[str, Any]) -> str:
    median = benchmark.get("median_price")
    if isinstance(median, (int, float)) and median > 0:
        label = benchmark.get("label") or "市场基准"
        sample_count = benchmark.get("sample_count") or 0
        return f"{label} ¥{float(median):.2f}（样本 {sample_count} 个）"
    reason = benchmark.get("insufficient_reason") or "样本不足，暂按历史低价判断。"
    return f"市场基准样本不足（{reason}）"


def _emit_drop_summary(
    repo: Repository, bus, drops: list[dict], user_id: str | None = None
) -> None:
    """旧汇总模板兼容入口；FR-08 新链路不再调用。"""
    task_id = drops[0].get("task_id") or ""
    ordered = sorted(drops, key=lambda d: d["drop_pct"], reverse=True)
    top = ordered[0]
    total_drop = sum(d["drop_pct"] for d in drops)
    summary_line = "；".join(
        f"{d['item_title'] or d['item_id']} ¥{d['new_price']:.2f}（-{d['drop_pct'] * 100:.1f}%）"
        for d in ordered[:5]
    )
    more = len(ordered) - 5
    message_text = (
        f"{len(drops)} 个商品降价，最大降幅 {top['drop_pct'] * 100:.1f}%：{summary_line}"
        + (f" 等共 {len(drops)} 条" if more > 0 else "")
    )
    try:
        event_row = {
            "type": EventType.PRICE_DROPPED.value,
            "task_id": task_id or None,
            "stage": "price_drop",
            "level": "info",
            "message": message_text,
            "payload": json.dumps({"summary": True, "drops": ordered}, ensure_ascii=False),
        }
        if user_id:
            event_row["user_id"] = user_id
        repo.save_event(event_row)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[price-watch] 汇总事件写入失败: {e}")
    try:
        repo.add_notification(
            level="warn",
            category=NotificationCategory.PRICE.value,
            title=f"降价汇总：{len(drops)} 个商品降价（最大 {top['drop_pct'] * 100:.1f}%）",
            message=message_text,
            link="/m/items/",
            dedup_key=f"price_drop_summary:{task_id}:{int(total_drop * 10000)}:{len(drops)}",
            reset_read=True,
            user_id=user_id,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[price-watch] 汇总站内通知写入失败: {e}")
    if bus is not None:
        try:
            bus.publish_nowait(Event(
                type=EventType.PRICE_DROPPED,
                task_id=task_id,
                item_id=top["item_id"],
                user_id=user_id or "",
                payload={"summary": True, "drops": ordered, "count": len(ordered)},
            ))
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[price-watch] 汇总渠道推送发布失败: {e}")


def _write_station_notification(
    repo: Repository,
    info: dict[str, Any],
    dedup_key: str,
    user_id: str | None,
) -> None:
    item_id = info["item_id"]
    benchmark_text = _benchmark_text(info.get("benchmark") or {})
    threshold = float(info.get("threshold") or 0.0)
    prev_min = float(info.get("prev_min_price") or 0.0)
    new_price = float(info.get("new_price") or 0.0)
    drop_pct = float(info.get("drop_pct") or 0.0)
    repo.add_notification(
        level="warn",
        category=NotificationCategory.PRICE.value,
        title=f"降价提醒：{info.get('item_title') or item_id}",
        message=(
            f"现价 ¥{new_price:.2f}（历史最低 ¥{prev_min:.2f}，"
            f"降幅 {drop_pct * 100:.1f}%，阈值 {threshold * 100:.1f}%）；"
            f"{benchmark_text}。"
        ),
        link=info.get("deep_link") or "/m/items/",
        dedup_key=dedup_key,
        reset_read=True,
        user_id=user_id,
    )


def _write_price_drop_event(repo: Repository, info: dict, item_id: str, user_id: str | None) -> None:
    """写入降价事件时间线，失败只告警。"""
    try:
        event_row = {
            "type": EventType.PRICE_DROPPED.value,
            "task_id": info.get("task_id") or None,
            "item_id": item_id,
            "stage": "price_drop",
            "level": "info",
            "message": f"降价提醒：{info['item_title'] or item_id} "
                       f"{info['prev_min_price']:.2f} → {info['new_price']:.2f}"
                       f"（-{info['drop_pct'] * 100:.1f}%）",
            "payload": json.dumps(info, ensure_ascii=False),
        }
        if user_id:
            event_row["user_id"] = user_id
        repo.save_event(event_row)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[price-watch] 事件时间线写入失败: {e}")


def _publish_price_drop(bus, info: dict, item_id: str, user_id: str | None) -> None:
    """发布 8 渠道推送事件，失败只告警。"""
    if bus is None:
        return
    try:
        bus.publish_nowait(Event(
            type=EventType.PRICE_DROPPED,
            task_id=info.get("task_id") or "",
            item_id=item_id,
            user_id=user_id or "",
            payload=info,
        ))
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[price-watch] 渠道推送事件发布失败: {e}")


def _emit_drop_notifications(
    repo: Repository, bus, info: dict, user_id: str | None = None
) -> None:
    """降价三路通知（每路独立容错，任何一路失败不影响其他路）。"""
    item_id = info["item_id"]
    dedup_key = _drop_dedup_key(info)
    run_id = str(info.get("run_id") or "").strip()
    if _notification_exists(repo, dedup_key, user_id):
        # 同一轮重复观察只更新站内卡片，不再写事件或触发 8 通道；无 run_id 的
        # 稳定指纹则完全跳过，避免历史同价通知被更新。
        if run_id:
            try:
                _write_station_notification(repo, info, dedup_key, user_id)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[price-watch] 同轮站内通知更新失败: {e}")
        return
    _write_price_drop_event(repo, info, item_id, user_id)
    try:
        _write_station_notification(repo, info, dedup_key, user_id)
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[price-watch] 站内通知写入失败: {e}")
    # 8 渠道推送（免打扰时段降级由 NotifierHub 处理）
    _publish_price_drop(bus, info, item_id, user_id)
