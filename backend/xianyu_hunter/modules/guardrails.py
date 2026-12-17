"""FR-12 服务端执行护栏校验层（T06790）

PRD 验收口径：价格上限、类目白名单、每日单量、冷却时间、确认窗口、重复检查
六条规则在执行侧全部服务端二次校验；任一不通过即中止；中止原因写入执行记录。

设计约束：
- 只读校验，不产生副作用；落库由调用方（Buyer）通过 record_guard_verdict 完成；
- 口径与既有链路同源，不改变既有生产行为：
  * 每日单量复用 buyer.max_orders_per_day（实时 YAML）+ repo.count_real_orders_since
    （UTC 自然日、排除 dry_run 演练单）；
  * 重复检查复用 repo.find_order_by_task_item（非失败订单即视为已占）；
  * 价格上限复用任务 max_price（与 FR-10 预检 price 项同口径，但取 DB 最新价）；
- 类目白名单 / 冷却时间 / 确认窗口是本期新增规则，默认关闭（guard_config 未配置
  即不拦截），避免历史任务行为突变；启用后缺证据按失败处理（护栏 fail-closed）。

任务级配置落 tasks.guard_config（JSON，与 search_config 等同一存储模式）：
    {"allowed_categories": ["相机", "数码"], "cooldown_seconds": 120,
     "confirm_window_minutes": 30}
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from loguru import logger

GUARD_VERSION = "fr12-v1"

# 与 PRD FR-12 六条规则一一对应；顺序即报告展示顺序
GUARD_KEYS: tuple[str, ...] = (
    "price", "category", "daily", "cooldown", "window", "duplicate",
)

GUARD_LABELS: dict[str, str] = {
    "price": "价格上限",
    "category": "类目白名单",
    "daily": "每日单量",
    "cooldown": "冷却时间",
    "window": "确认窗口",
    "duplicate": "重复检查",
}

# 中止原因写入执行记录（events 表）的事件类型；前端 label 见 constants/eventTypes.ts
GUARD_EVENT_TYPE = "task.buy_guard"

# raw_json 中可接受的类目字段（闲鱼详情页结构不稳定，取到任一即认为有证据）
_CATEGORY_JSON_KEYS = ("categoryName", "topCategoryName", "category", "cateName")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def parse_guard_config(task: dict | None) -> dict[str, Any]:
    """从任务行解析 guard_config；非法 JSON / 缺列一律视为未启用（返回空 dict）"""
    raw = (task or {}).get("guard_config")
    if not raw:
        return {}
    try:
        cfg = json.loads(raw) if isinstance(raw, str) else dict(raw)
    except (TypeError, ValueError):
        logger.warning("[Guardrails] tasks.guard_config 非法 JSON，按未启用处理")
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _extract_categories(mapping: dict) -> list[str]:
    """从单个映射中提取非空类目值（按固定键顺序）。"""
    found: list[str] = []
    for key in _CATEGORY_JSON_KEYS:
        val = mapping.get(key)
        if isinstance(val, str) and val.strip():
            found.append(val.strip())
    return found


def _raw_categories(raw: Any, already: list[str]) -> list[str]:
    """解析 raw_json 兜底来源并追加未出现过的类目值。"""
    if not raw:
        return []
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    return [c for c in _extract_categories(data) if c not in already]


def _item_categories(item: dict | None) -> list[str]:
    """从商品行提取类目证据：顶层字段优先，其次 raw_json 已知键"""
    if not item:
        return []
    found = _extract_categories(item)
    found.extend(_raw_categories(item.get("raw_json"), found))
    return found


def _daily_limit() -> int:
    """单日真实落单上限（与 Buyer._daily_order_limit 同口径：实时读 YAML，0＝不限制）"""
    try:
        from xianyu_hunter.infra.yaml_config import get_config
        return int(get_config().buyer.max_orders_per_day)
    except Exception:  # noqa: BLE001 - 读不到配置视为不限制，与 Buyer 回落链一致
        return 0


def _check_price(task: dict | None, item: dict | None) -> tuple[bool, str]:
    max_price = (task or {}).get("max_price")
    price = (item or {}).get("price")
    if task is None:
        return False, "任务不存在，无法校验价格上限"
    if item is None:
        return False, "商品记录不存在，无法校验价格上限"
    if max_price is None:
        return True, ""
    if price is not None and float(price) > float(max_price):
        return False, f"最新价 ¥{price:g} 超过任务上限 ¥{max_price:g}"
    return True, ""


def _check_category(cfg: dict, item: dict | None) -> tuple[bool, str]:
    allowed = [str(c).strip() for c in (cfg.get("allowed_categories") or []) if str(c).strip()]
    if not allowed:
        return True, ""
    cats = _item_categories(item)
    if not cats:
        return False, "商品缺少类目信息，无法命中类目白名单"
    if any(any(a in c or c in a for a in allowed) for c in cats):
        return True, ""
    return False, f"商品类目 {'/'.join(cats)} 不在白名单 {'/'.join(allowed)} 内"


def _check_daily(repo, now: datetime) -> tuple[bool, str]:
    limit = _daily_limit()
    if limit <= 0:
        return True, ""
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    used = repo.count_real_orders_since(today_start)
    if used >= limit:
        return False, f"单日真实落单上限 {limit} 已用尽（今日已落 {used} 单）"
    return True, ""


def _check_cooldown(repo, cfg: dict, now: datetime) -> tuple[bool, str]:
    cooldown_sec = cfg.get("cooldown_seconds")
    if not cooldown_sec or float(cooldown_sec) <= 0:
        return True, ""
    last_at = repo.last_real_order_at()
    if last_at is None:
        return True, ""
    gap = (now - last_at).total_seconds()
    if gap < float(cooldown_sec):
        return False, (
            f"距上一笔真实落单仅 {int(gap)}s，未达冷却时间 {int(float(cooldown_sec))}s"
        )
    return True, ""


def _check_window(item: dict | None, cfg: dict, now: datetime) -> tuple[bool, str]:
    window_min = cfg.get("confirm_window_minutes")
    if not window_min or float(window_min) <= 0:
        return True, ""
    last_seen = (item or {}).get("last_seen")
    if not isinstance(last_seen, datetime):
        return False, "缺少商品最近采集时间，无法确认窗口有效"
    if last_seen.tzinfo is not None:
        last_seen = last_seen.astimezone(timezone.utc).replace(tzinfo=None)
    age_min = (now - last_seen).total_seconds() / 60.0
    if age_min > float(window_min):
        return False, (
            f"价格证据已过期 {int(age_min)} 分钟，超出确认窗口 {int(float(window_min))} 分钟"
        )
    return True, ""


def _check_duplicate(repo, task: dict | None, task_id: str, item_id: str) -> tuple[bool, str]:
    existing = repo.find_order_by_task_item(task_id, item_id) if task is not None else None
    if existing:
        return False, f"已存在订单 {existing.get('order_no') or existing.get('id')}"
    return True, ""


def verify_execution_guards(
    repo,
    task_id: str,
    item_id: str,
    *,
    user_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行前六规则服务端二次校验。

    返回 verdict：
        {"passed": bool, "failed_keys": [...], "checks": [
            {"key","label","passed","reason"}, ...],
         "task_id","item_id","version","at"}
    任一规则不通过 → 调用方必须中止执行，并用 record_guard_verdict 落执行记录。
    缺任务/缺商品数据时相关规则按失败处理（执行护栏宁停勿错）。
    """
    now = now or _utcnow()
    # 兼容旧式 fake 仓库的 get_task(task_id) 单参签名；user_id 过滤仅在显式传入时生效
    task = repo.get_task(task_id, user_id) if user_id is not None else repo.get_task(task_id)
    item = repo.get_item(item_id)
    cfg = parse_guard_config(task)

    # 六条护栏按固定顺序校验：价格上限/类目白名单/每日单量/冷却时间/确认窗口/重复检查
    results = [
        ("price", _check_price(task, item)),
        ("category", _check_category(cfg, item)),
        ("daily", _check_daily(repo, now)),
        ("cooldown", _check_cooldown(repo, cfg, now)),
        ("window", _check_window(item, cfg, now)),
        ("duplicate", _check_duplicate(repo, task, task_id, item_id)),
    ]
    checks = [
        {"key": key, "label": GUARD_LABELS[key], "passed": bool(passed), "reason": reason}
        for key, (passed, reason) in results
    ]
    failed = [c for c in checks if not c["passed"]]
    return {
        "version": GUARD_VERSION,
        "at": now.isoformat(timespec="seconds"),
        "task_id": task_id,
        "item_id": item_id,
        "passed": not failed,
        "failed_keys": [c["key"] for c in failed],
        "checks": checks,
    }


def block_message(verdict: dict[str, Any]) -> str:
    """中止原因（供 BuyResult.error / 事件 message），列全部未通过项"""
    reasons = [f"{c['label']}：{c['reason']}" for c in verdict["checks"] if not c["passed"]]
    return "执行护栏拦截[" + "；".join(reasons) + "]" if reasons else ""


def record_guard_block(repo, task_id: str, item_id: str, key: str, reason: str) -> None:
    """既有单点护栏（重复/每日额度等）拦截时的补记：只含失败项的执行记录"""
    record_guard_verdict(repo, {
        "version": GUARD_VERSION,
        "at": _utcnow().isoformat(timespec="seconds"),
        "task_id": task_id,
        "item_id": item_id,
        "passed": False,
        "failed_keys": [key],
        "checks": [{"key": key, "label": GUARD_LABELS[key], "passed": False, "reason": reason}],
    })


def record_guard_verdict(repo, verdict: dict[str, Any], *, stage: str = "buy_guard") -> None:
    """把护栏判定写入执行记录（events 表）。失败只告警，不得反向阻断主流程。"""
    try:
        repo.save_event({
            "type": GUARD_EVENT_TYPE,
            "task_id": verdict.get("task_id"),
            "stage": stage,
            "level": "warn" if not verdict["passed"] else "info",
            "message": block_message(verdict) or
                       f"执行护栏六项二次校验全部通过（{verdict['item_id']}）",
            "payload": json.dumps(verdict, ensure_ascii=False),
        })
    except Exception as e:  # noqa: BLE001
        logger.warning("[Guardrails] 护栏执行记录写入失败: {}", e)
