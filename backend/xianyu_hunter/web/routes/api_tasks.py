"""任务 API - 增删改查、启停控制"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, Field, model_validator

from xianyu_hunter.domain.task import TaskMode
from xianyu_hunter.container import Container
from xianyu_hunter.infra.db_models import _utcnow
from xianyu_hunter.infra.yaml_config import get_config
from xianyu_hunter.modules.scheduler import ResumeBlockedError
from xianyu_hunter.modules.schedule_policy import compute_next_run
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

# S1192: 提取重复的错误消息常量
_TASK_NOT_FOUND = "任务不存在"
_FORBIDDEN_TASK = "无权访问此任务"

# ============== 演练入口频控（PRD FR-C3-5，REQ-015） ==============
# 同任务两次演练最小间隔：演练与真实抢购共用浏览器会话，
# 风控指纹一致，高频演练会触发风控（这是特性不是缺陷，PRD 已注明）
_DRY_RUN_MIN_INTERVAL_SEC = 60.0
# 模块级状态：进程内频控与并发互斥（单进程桌面端，无需分布式锁）
_dry_run_last_triggered: dict[str, float] = {}
_dry_run_running: set[str] = set()
# 演练后台任务的强引用集合：asyncio 只对 task 持弱引用，局部变量出栈后若无人引用，
# task 可能被 GC 导致演练被中途取消；任务结束后通过 done_callback 自动移出集合
_dry_run_tasks: set[asyncio.Task[Any]] = set()


def _check_task_ownership(
    container: Container, task_id: str, request: Request
) -> dict[str, Any]:
    """校验任务归属权，不属于当前用户则 403

    为什么用 403 而非 404：泄露 task_id 存在性本身是信息泄露，
    但 404 会让前端难以区分"任务不存在"与"无权访问"，这里选 403 明确语义。
    日志记录越权尝试便于审计（仅记录 user_id 与 task_id，不含敏感字段）。
    """
    t = container.repo.get_task(task_id)
    if not t:
        raise HTTPException(status_code=404, detail=_TASK_NOT_FOUND)
    user_id = getattr(request.state, "user_id", "default")
    if t.get("user_id") != user_id:
        logger.warning(
            "越权访问任务拒绝：user={} task={} owner={}",
            user_id, task_id, t.get("user_id"),
        )
        raise HTTPException(status_code=403, detail=_FORBIDDEN_TASK)
    return t


class _TaskScheduleInput(BaseModel):
    cron: str | None = "*/5 * * * *"
    use_cron: bool | None = False
    interval_seconds: int | None = Field(None, ge=30, le=3600)
    jitter_seconds: int | None = Field(0, ge=0, le=300)
    quiet_hours_start: str | None = Field(None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    quiet_hours_end: str | None = Field(None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")


def _validate_quiet_pair(start: str | None, end: str | None) -> None:
    if (start is None) != (end is None):
        raise ValueError("免打扰开始和结束时间必须同时设置或同时关闭")


class TaskCreate(_TaskScheduleInput):
    keyword: str = Field(..., min_length=1, max_length=80)
    name: str = ""
    min_price: float | None = None
    max_price: float | None = None
    # 仅展示最近 N 天内发布的商品（None 表示不过滤）
    max_publish_days: int | None = None
    # T02963 裁决：建任务的默认值只在这里定义（domain 已改必填），取最保守的 notify
    mode: str = "notify"
    region: str | None = None
    exclude_words: list[str] = []
    # 闲鱼筛选标签（与 goofish.com 搜索页复选框一致）
    # 可选值：personal_idle, verified, account_guarantee, free_shipping,
    #         super_shop, brand_new, strict_select, resale
    search_filters: list[str] = []
    # 调度配置：修复前端 cron 配置断层（之前字段被 Pydantic 静默丢弃）
    cron: str = "*/5 * * * *"
    use_cron: bool = False
    # interval_seconds: None 表示沿用全局 task_scheduler.default_interval_seconds
    # 为什么改为 None：让全局配置可热更新生效，无需重启服务即可调整新建任务默认采集周期
    # 为什么用 int 而非 float：DB schema 中 interval_seconds 是 INTEGER，float 会被 SQLite 截断且
    # 前端 Task.interval_seconds: number 无法区分 60 与 60.0，统一为 int 保持类型一致
    interval_seconds: int | None = Field(None, ge=30, le=3600)
    # AI 评估任务级配置：激活已有 DB 字段
    # eval_threshold: 任务级 pass_score 覆盖（None 表示沿用全局 eval.pass_score）
    eval_threshold: int | None = Field(None, ge=0, le=100)
    # ai_prompt: 任务级 AI 评估提示词（None 表示不使用自定义提示词）
    ai_prompt: str | None = None
    # 权威源字段：通知触发开关，启用后仅对价格≤捡漏价(P10)的商品触发通知
    # 默认 False 保持向后兼容；mode=notify 时仍生效（仅通知模式本身就只通知）
    notify_bargain_only: bool = Field(False, description="权威源：仅对价格≤捡漏价的商品触发通知")
    # 权威源字段：自动下单触发开关，启用后仅对价格≤捡漏价(P10)的商品执行自动下单
    # mode=notify 时无意义（仅通知模式不下单）；mode=auto/semi_auto/confirm 时生效
    auto_buy_bargain_only: bool = Field(False, description="权威源：仅对价格≤捡漏价的商品执行自动下单")
    # 演练模式（PRD FR-C3-1）：True 时抢单在支付页打开前硬中止，不产生真实订单
    dry_run: bool = Field(True, description="演练模式：抢单链路完整走一遍但下单前硬中止")
    # 任务级配置覆盖（JSON dict）：为空表示沿用全局配置
    # 为什么用 dict 而非结构化模型：任务级覆盖字段稀疏，dict 灵活且与前端表单直通；
    # 合并逻辑在 startup.py 中实现（任务级覆盖全局）
    search_config: dict[str, Any] | None = None
    price_config: dict[str, Any] | None = None
    antidetect_config: dict[str, Any] | None = None
    # eval_config: 任务级覆盖 AppConfig.eval（如 auto_collect_official/auto_collect_max_per_run）
    # 与 search_config 等保持一致的 dict 存储模式，None 表示沿用全局
    eval_config: dict[str, Any] | None = None
    # guard_config: FR-12 执行护栏任务级配置（allowed_categories/cooldown_seconds/
    # confirm_window_minutes），dict 存储模式与其余覆盖字段一致
    guard_config: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _validate_quiet_window(self):
        _validate_quiet_pair(self.quiet_hours_start, self.quiet_hours_end)
        return self


class TaskUpdate(_TaskScheduleInput):
    name: str | None = None
    keyword: str | None = None
    min_price: float | None = None
    max_price: float | None = None
    max_publish_days: int | None = None
    mode: str | None = None
    status: str | None = None
    region: str | None = None
    # 与 TaskCreate 对齐：允许编辑闲鱼筛选标签和排除词（JSON 序列化存入 DB）
    search_filters: list[str] | None = None
    exclude_words: list[str] | None = None
    # 调度配置由 _TaskScheduleInput 统一提供三态更新
    # AI 评估任务级配置（与 TaskCreate 对齐）
    eval_threshold: int | None = Field(None, ge=0, le=100)
    ai_prompt: str | None = None
    # 权威源字段：与 TaskCreate 对齐，PATCH 三态语义（未传=不更新，传 bool=更新）
    notify_bargain_only: bool | None = Field(None, description="权威源：仅对价格≤捡漏价的商品触发通知")
    auto_buy_bargain_only: bool | None = Field(None, description="权威源：仅对价格≤捡漏价的商品执行自动下单")
    # 演练模式：PATCH 三态语义（未传=不更新，传 bool=更新）
    dry_run: bool | None = Field(None, description="演练模式：抢单链路完整走一遍但下单前硬中止")
    # 任务级配置覆盖：传 None 清除覆盖，传 dict 设置覆盖
    search_config: dict[str, Any] | None = None
    price_config: dict[str, Any] | None = None
    # antidetect_config: 字段保留以兼容旧数据，但前端 UI 已移除任务级反检测覆盖（F4 修复）
    # AntiDetect 是 container 级共享单例，任务级覆盖架构上不可行；前端始终传 null
    antidetect_config: dict[str, Any] | None = None
    eval_config: dict[str, Any] | None = None
    # FR-12 执行护栏配置：PATCH 三态语义与其余覆盖字段一致（传 None 清除）
    guard_config: dict[str, Any] | None = None


@router.get("")
def list_tasks(
    request: Request,
    status: str | None = None,
    q: str | None = None,
    limit: int = 50,
    offset: int = 0,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """列出任务；支持 status 过滤、关键词搜索、limit/offset 分页。

    - 默认 limit=50：百级任务列表一次性够用，避免前端渲染 1k+ 节点
    - 客户端渲染器会自己再细分页（前端 pageSize=20）
    - 同时返回 total 字段，前端用来算总页数
    - 多用户隔离：按 request.state.user_id 过滤当前账号任务
    - q：任务名 / 关键词 / 任务 ID 模糊匹配（走 SQL，保证跨页搜索命中）
    """
    # 防滥用：限制 limit 上限，避免一次性拉 1w 行拖垮 sqlite
    limit = max(1, min(limit, 200))
    offset = max(0, offset)
    # 搜索词做长度与空白裁剪，避免超长 LIKE 串拖慢查询
    keyword = (q or "").strip()[:64] or None
    # repo 层已默认排除 deleted 任务，统一由 SQL 层过滤以保证 limit/offset 准确性
    effective_status = status
    # 与 _check_task_ownership 保持一致：用 "default" 兜底，避免 user_id=None 时
    # list_tasks_with_last_seen / count_tasks 不附加 WHERE user_id 过滤导致跨用户泄露
    user_id = getattr(request.state, "user_id", "default")
    rows = container.repo.list_tasks_with_last_seen(
        status=effective_status, limit=limit, offset=offset, user_id=user_id, q=keyword,
    )
    for row in rows:
        row["next_run_at"] = _next_run_for_task(container, row)
    total = container.repo.count_tasks(status=effective_status, user_id=user_id, q=keyword)
    return {
        "items": rows,
        "count": len(rows),
        "total": total,
        "limit": limit,
        "offset": offset,
        "q": keyword,
    }


@router.get("/options")
def list_task_options(
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """任务下拉候选（id + name + keyword），供「与列表分页解耦」的选择器使用。

    为什么单独开一个端点而不是让前端把 list_tasks 的 limit 调大：
    list_tasks 的 limit 有 200 上限（要带 config 大字段 + JOIN items 聚合 last_seen），
    而下拉只需要三个轻字段，可以给到 repo 层的 TASK_OPTIONS_LIMIT。
    多用户隔离与 list_tasks 完全一致：同样按 request.state.user_id 过滤。
    必须声明在 /{task_id} 之前，否则 "options" 会被当成 task_id 匹配掉。
    """
    user_id = getattr(request.state, "user_id", "default")
    rows = container.repo.list_task_options(user_id=user_id)
    return {"items": rows, "count": len(rows)}


_JSON_CONFIG_FIELDS = ("search_config", "price_config", "antidetect_config", "eval_config")
_JSON_LIST_FIELDS = ("exclude_words", "search_filters", "notifier_channels")


def _decode_task_fields(task: dict[str, Any]) -> dict[str, Any]:
    decoded = dict(task)
    for field in (*_JSON_CONFIG_FIELDS, *_JSON_LIST_FIELDS, "execution_state"):
        value = decoded.get(field)
        if isinstance(value, str):
            try:
                decoded[field] = json.loads(value) if value else None
            except json.JSONDecodeError:
                pass
    return decoded


def _serialize_task_for_write(task: dict[str, Any]) -> dict[str, Any]:
    serialized = dict(task)
    for field in (*_JSON_CONFIG_FIELDS, *_JSON_LIST_FIELDS, "execution_state"):
        if isinstance(serialized.get(field), (list, dict)):
            serialized[field] = json.dumps(serialized[field], ensure_ascii=False)
    return serialized


def _task_row_from_create(body: TaskCreate, task_id: str, user_id: str) -> dict[str, Any]:
    if body.min_price is not None and body.max_price is not None and body.min_price > body.max_price:
        raise HTTPException(status_code=400, detail="min_price 不能大于 max_price")
    try:
        mode = TaskMode(body.mode)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"未知 mode: {body.mode}") from exc
    interval_seconds = body.interval_seconds
    if interval_seconds is None:
        interval_seconds = get_config().task_scheduler.default_interval_seconds
    return {
        "id": task_id,
        "name": body.name or body.keyword,
        "keyword": body.keyword,
        "min_price": body.min_price,
        "max_price": body.max_price,
        "max_publish_days": body.max_publish_days,
        "mode": mode.value,
        "region": body.region,
        "exclude_words": json.dumps(body.exclude_words, ensure_ascii=False),
        "search_filters": json.dumps(body.search_filters, ensure_ascii=False),
        "cron": body.cron,
        "use_cron": 1 if body.use_cron else 0,
        "interval_seconds": interval_seconds,
        "jitter_seconds": body.jitter_seconds or 0,
        "quiet_hours_start": body.quiet_hours_start,
        "quiet_hours_end": body.quiet_hours_end,
        "eval_threshold": body.eval_threshold,
        "ai_prompt": body.ai_prompt,
        "notify_bargain_only": 1 if body.notify_bargain_only else 0,
        "auto_buy_bargain_only": 1 if body.auto_buy_bargain_only else 0,
        "dry_run": 1 if body.dry_run else 0,
        "search_config": json.dumps(body.search_config, ensure_ascii=False) if body.search_config else None,
        "price_config": json.dumps(body.price_config, ensure_ascii=False) if body.price_config else None,
        "antidetect_config": json.dumps(body.antidetect_config, ensure_ascii=False) if body.antidetect_config else None,
        "eval_config": json.dumps(body.eval_config, ensure_ascii=False) if body.eval_config else None,
        "guard_config": json.dumps(body.guard_config, ensure_ascii=False) if body.guard_config else None,
        "user_id": user_id,
    }


@router.post("")
def create_task(
    body: TaskCreate,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    tid = f"t{uuid.uuid4().hex[:8]}"
    user_id = getattr(request.state, "user_id", "default")
    task = _task_row_from_create(body, tid, user_id)
    container.repo.upsert_task(task)
    task["next_run_at"] = compute_next_run(task).isoformat()
    return {"ok": True, "id": tid, "task": task}


class CloneTaskBody(BaseModel):
    name: str | None = Field(None, max_length=120)


@router.post("/{task_id}/clone")
def clone_task(
    task_id: str,
    body: CloneTaskBody,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    source = _decode_task_fields(_check_task_ownership(container, task_id, request))
    create_values = {key: source.get(key) for key in TaskCreate.model_fields}
    create_values["keyword"] = source.get("keyword") or "未命名"
    create_values["name"] = body.name or f"{source.get('name') or source['keyword']} 副本"
    try:
        parsed = TaskCreate.model_validate(create_values)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    tid = f"t{uuid.uuid4().hex[:8]}"
    cloned = _task_row_from_create(parsed, tid, getattr(request.state, "user_id", "default"))
    cloned.update(status="paused", dry_run=1)
    if source.get("notifier_channels") is not None:
        cloned["notifier_channels"] = json.dumps(source["notifier_channels"], ensure_ascii=False)
    container.repo.upsert_task(cloned)
    cloned["next_run_at"] = None
    return {"ok": True, "id": tid, "task": cloned}


def _next_run_for_task(container: Container, task: dict[str, Any]) -> str | None:
    if task.get("status") != "running":
        return None
    scheduler = getattr(container, "scheduler", None)
    scheduled = scheduler.get_next_run_at(task["id"]) if scheduler is not None else None
    value = scheduled or compute_next_run(task)
    return value.isoformat() if hasattr(value, "isoformat") else value


@router.post("/schedule-preview")
def preview_schedule(body: _TaskScheduleInput) -> dict[str, Any]:
    try:
        _validate_quiet_pair(body.quiet_hours_start, body.quiet_hours_end)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    values = body.model_dump()
    values["interval_seconds"] = values.get("interval_seconds") or get_config().task_scheduler.default_interval_seconds
    next_run = compute_next_run(values, min_interval_seconds=get_config().antidetect.min_delay_ms / 1000.0)
    return {"next_run_at": next_run.isoformat(), "timezone": "UTC"}


@router.get("/{task_id}")
def get_task(
    task_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    # 多用户隔离：校验任务归属权，不属于当前用户返回 403
    t = _check_task_ownership(container, task_id, request)
    # 任务级配置覆盖字段：JSON 字符串解析为 dict，便于前端直接消费
    # 为什么在后端解析：避免前端重复实现 JSON 解析逻辑，且与 exclude_words/search_filters 的字符串返回保持兼容
    for cfg_field in ("search_config", "price_config", "antidetect_config", "eval_config"):
        raw = t.get(cfg_field)
        if isinstance(raw, str) and raw.strip():
            try:
                t[cfg_field] = json.loads(raw)
            except json.JSONDecodeError:
                t[cfg_field] = None
        elif raw is None:
            t[cfg_field] = None
    t["next_run_at"] = _next_run_for_task(container, t)
    return t


def _normalize_task_updates(raw: dict[str, Any]) -> dict[str, Any]:
    """规范化 TaskUpdate 字段，集中处理 mode/JSON/None/bool 转换

    拆出主流程避免十几个独立 if 拉高 update_task 认知复杂度。
    顺序与原实现一致：mode → JSON 列表字段 → NOT NULL 字段 None 剔除 → bool→int → 配置覆盖。
    """
    updates: dict[str, Any] = dict(raw)
    _apply_mode_update(updates)
    _serialize_json_list_fields(updates)
    _drop_null_nullable_core_fields(updates)
    _convert_bool_fields_to_int(updates)
    _serialize_config_overrides(updates)
    return updates


def _apply_mode_update(updates: dict[str, Any]) -> None:
    """mode 字段校验为 TaskMode 枚举，无效值返回 400"""
    if "mode" not in updates:
        return
    try:
        updates["mode"] = TaskMode(updates["mode"]).value
    except ValueError:
        raise HTTPException(status_code=400, detail=f"未知 mode: {updates['mode']}")


def _serialize_json_list_fields(updates: dict[str, Any]) -> None:
    """search_filters / exclude_words 需 JSON 序列化后存入 DB（与 create_task 保持一致）"""
    for field in ("search_filters", "exclude_words"):
        if field in updates:
            updates[field] = json.dumps(updates[field], ensure_ascii=False)


def _drop_null_nullable_core_fields(updates: dict[str, Any]) -> None:
    """use_cron / interval_seconds 在 DB 中 NOT NULL，传 null 视为"不更新"

    为什么不像 search_config 那样允许 null：这两个是核心调度字段，不是覆盖字段。
    """
    for field in ("use_cron", "interval_seconds", "jitter_seconds"):
        if updates.get(field) is None:
            updates.pop(field, None)


def _convert_bool_fields_to_int(updates: dict[str, Any]) -> None:
    """bool 字段转 INTEGER 存储（DB schema 与 use_cron 一致用 0/1）

    覆盖字段：use_cron / notify_bargain_only / auto_buy_bargain_only / dry_run
    为什么统一处理：4 个字段都是 bool→int 转换，提取避免重复 if
    """
    for field in ("use_cron", "notify_bargain_only", "auto_buy_bargain_only", "dry_run"):
        if field in updates and updates[field] is not None:
            updates[field] = 1 if updates[field] else 0


_CONFIG_OVERRIDE_FIELDS = ("search_config", "price_config", "antidetect_config",
                           "eval_config", "guard_config")


def _serialize_config_overrides(updates: dict[str, Any]) -> None:
    """任务级配置覆盖：JSON 序列化存 DB，空值保留 None（运行时视为无覆盖）"""
    for field in _CONFIG_OVERRIDE_FIELDS:
        if field in updates:
            val = updates[field]
            updates[field] = json.dumps(val, ensure_ascii=False) if val else None


@router.patch("/{task_id}")
def update_task(
    task_id: str,
    body: TaskUpdate,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    # 多用户隔离：校验任务归属权
    t = _check_task_ownership(container, task_id, request)
    # 使用 exclude_unset=True 区分"未传"和"传 null"：
    # - 未传的字段被排除（跳过更新）
    # - 传 null 的字段被包含（清除覆盖/设为 NULL）
    # 这解决了前端"清除覆盖"时 null 被跳过导致旧值保留的 bug
    updates = _normalize_task_updates(body.model_dump(exclude_unset=True))
    if "quiet_hours_start" in updates or "quiet_hours_end" in updates:
        try:
            _validate_quiet_pair(
                updates.get("quiet_hours_start", t.get("quiet_hours_start")),
                updates.get("quiet_hours_end", t.get("quiet_hours_end")),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    t.update(updates)
    container.repo.upsert_task(_serialize_task_for_write(t))
    scheduler = getattr(container, "scheduler", None)
    if scheduler is not None:
        scheduler.update_task(task_id, updates)
    return {"ok": True, "task": t, "next_run_at": _next_run_for_task(container, t)}


@router.delete("/{task_id}")
def delete_task(
    task_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """删除任务及所有关联数据（task_links、items、events、orders、deps）

    不再使用软删除，直接物理删除避免垃圾数据积累。
    多用户隔离：仅允许删除当前账号拥有的任务。
    """
    # 多用户隔离：校验任务归属权
    _check_task_ownership(container, task_id, request)
    user_id = getattr(request.state, "user_id", "default")

    # 级联删除所有关联数据
    cascade = container.repo.delete_task_cascade(task_id)

    # 最后删除任务本身（传入 user_id 兜底）
    container.repo.update_task_status(task_id, "deleted", user_id=user_id)

    # 清理 scheduler 内存中该任务的冷却期记录，避免长期运行后字典无限增长
    # 为什么用 try/except：scheduler 实例可能未注册该任务（Web only 模式），忽略 KeyError
    try:
        container.scheduler.drop_task_state(task_id)
    except Exception as e:  # noqa: BLE001
        logger.debug("清理 scheduler 任务状态失败（忽略）: {}", e)

    return {
        "ok": True,
        "id": task_id,
        "cascade": cascade,
    }


@router.get("/{task_id}/runs")
def get_task_runs(
    task_id: str,
    request: Request,
    range_hours: int = 24,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """F-09 任务运行历史：按时间窗聚合 events 表中的运行记录

    返回格式：
    {
        "task_id": "t1234",
        "runs": [
            {
                "start": "2026-06-08T10:00:00",
                "end": "2026-06-08T10:05:00",
                "event_count": 12,
                "hit_count": 3,
                "err_count": 0,
                "warn_count": 1,
                "duration_s": 12.5,
                "first_event_type": "search"
            }
        ],
        "idle_gaps": [
            {"from": "...", "to": "...", "duration_s": 2700}
        ],
        "total_runs": 5,
        "total_events": 60,
        "total_hits": 15
    }

    参数约束：
    - range_hours: 1~720（1 小时到 30 天），超出返回 422
    """
    # 参数校验
    if range_hours < 1 or range_hours > 720:
        raise HTTPException(status_code=422, detail="range_hours 须在 1~720 之间")
    # 多用户隔离：校验任务归属权
    _check_task_ownership(container, task_id, request)
    return container.repo.get_task_runs(task_id, range_hours=range_hours)



async def _hot_load_task_for_scheduler(
    container: Container, task_id: str, _user_id: str,
) -> tuple[bool, str]:
    """Hot-load an unregistered running task into the scheduler at runtime.

    Called when user clicks start/resume from UI but the task was not loaded
    during startup (e.g., task was created or status changed after service start).
    Returns (success, note).
    """
    raw = container.repo.get_task(task_id)
    if not raw:
        return False, "任务不存在"

    registered_ids = {t.id for t in container.scheduler.list_tasks()}
    if task_id in registered_ids:
        return True, "任务已在调度器中"

    worker = container.build_worker_from_raw_task(raw)
    if worker is None:
        return False, "无法构造任务 Worker（请确认任务状态为 running）"

    await container.scheduler.register(worker.task, worker)
    container.scheduler.start(task_id)
    logger.info(f"[Hot-load] 热加载任务 {task_id} 到调度器")
    return True, f"已启动任务 {task_id}（热加载）"


def _handle_scheduler_resume(container: Container, task_id: str, user_id: str) -> str:
    """resume 分支：scheduler.resume 失败时回滚 DB 到 paused 并抛 400

    P0-1/P0-2：Cookie 失效或冷却期内拒绝恢复，前端应提示用户重新登录。
    回滚 DB 状态：上方 update_task_status 已写入 "running"，
    但 scheduler 拒绝恢复，实际仍为 paused，需回滚避免 DB 与内存不一致。
    """
    try:
        container.scheduler.resume(task_id)
        return "已恢复调度器中的任务"
    except ResumeBlockedError as e:
        container.repo.update_task_status(task_id, "paused", user_id=user_id)
        raise HTTPException(status_code=400, detail=str(e))


async def _handle_scheduler_restart(container: Container, task_id: str, user_id: str) -> str:
    """restart 分支：stop + start，仅对已注册任务生效

    list_tasks 返回 Task 对象列表，需按 id 比较而非直接 in
    （Task 是 dataclass，in 会触发全字段 __eq__，字符串永不相等）。
    P0-1/P0-2：start 同样校验 Cookie 层 + 冷却期，失败时回滚 DB 到 stopped。
    """
    # 未注册任务（新建后未重启服务）需重启服务才会被加载
    registered_ids = {t.id for t in container.scheduler.list_tasks()}
    if task_id not in registered_ids:
        try:
            success, note = await _hot_load_task_for_scheduler(
                container, task_id, user_id,
            )
            if success:
                container.scheduler.start(task_id)
                return "已重启调度器中的任务（热加载）"
            return note
        except Exception:
            return "任务未注册到调度器，需重启服务加载"

    is_running = container.scheduler.is_running(task_id)
    if is_running:
        await container.scheduler.stop(task_id)
    try:
        container.scheduler.start(task_id)
        return "已重启调度器中的任务"
    except ResumeBlockedError as e:
        # 任务已被 stop，回滚 DB 到 stopped 保持与实际一致
        container.repo.update_task_status(task_id, "stopped", user_id=user_id)
        raise HTTPException(status_code=400, detail=str(e))


async def _dispatch_scheduler_action(
    container: Container, action: str, task_id: str, user_id: str,
) -> str:
    """按 action 分发到对应的 scheduler 内存操作，返回用户可读的 note

    主流程只负责 DB 写入与编排，scheduler 调用与异常兜底集中在此处
    以降低 control_task 的认知复杂度（S3776）。HTTPException 必须上抛，
    否则 P0-1/P0-2 的 ResumeBlockedError 400 会被兜底 except 吞掉。
    """
    try:
        if action == "pause":
            container.scheduler.pause(task_id)
            return "已暂停调度器中的任务"
        if action == "resume":
            return _handle_scheduler_resume(container, task_id, user_id)
        if action == "stop":
            await container.scheduler.stop(task_id)
            return "已停止调度器中的任务"
        if action == "restart":
            return await _handle_scheduler_restart(container, task_id, user_id)
        return ""  # 不会到达：上层已校验 action 合法性
    except KeyError as e:        # 任务未注册到 scheduler：尝试热加载后重试 resume
        try:
            success, note = await _hot_load_task_for_scheduler(
                container, task_id, user_id,
            )
            if success:
                container.scheduler.resume(task_id)
                return note
            return note
        except Exception:
            pass
        return f"调度器未注册该任务，仅 DB 状态已更新：{e}"
    except HTTPException:
        # P0-1/P0-2：ResumeBlockedError 转换的 400 需向上传播，不能被兜底 except 吞掉
        raise
    except Exception as e:  # noqa: BLE001 - 兜底防止 scheduler 异常导致 500
        # scheduler 内部异常（如 loop 关闭、协程取消）：DB 状态已更新，不阻断
        return f"调度器操作异常，仅 DB 状态已更新：{type(e).__name__}: {e}"


@router.get("/{task_id}/precheck")
def precheck_task_resume(
    task_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """恢复前置校验：前端"启动/恢复"按钮点击前调用，判断是否可恢复

    meta-rule #31 状态恢复前置校验：
    - 异常 pause（会话失效/连续失败）后直接 resume 会立即再次触发反爬，
      precheck 提前判断 root_cause 是否消除，避免"恢复→失效→暂停"无效循环
    - 返回结构化响应 {resume_blocked, reason_code, user_hint, retry_after, task_registered}
    - 前端根据 resume_blocked 决定是否弹出确认弹窗或直接阻断

    多用户隔离：仅允许校验当前账号拥有的任务。
    """
    _check_task_ownership(container, task_id, request)
    # collector 为 None 表示纯 web 模式（scheduler 未启动），
    # 此时 resume 不会有反爬风险，直接返回可恢复
    if container.collector is None:
        return {
            "resume_blocked": False,
            "reason_code": "ok",
            "user_hint": "纯 web 模式，无需校验",
            "retry_after": None,
            "task_registered": False,
        }
    return container.scheduler.precheck_resume(task_id)


@router.post("/{task_id}/control")
async def control_task(
    task_id: str,
    request: Request,
    action: str = "pause",
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """控制任务：pause / resume / stop / restart

    XH_WITH_SCHEDULER=1 模式下直接操作 scheduler 内存对象实时生效；
    纯 web 模式下仅改 DB（scheduler 未启动，需以 scheduler 模式重启才生效）。
    多用户隔离：仅允许控制当前账号拥有的任务。
    """
    # 多用户隔离：校验任务归属权
    _check_task_ownership(container, task_id, request)
    user_id = getattr(request.state, "user_id", "default")
    valid = {"pause": "paused", "resume": "running", "stop": "stopped", "restart": "running"}
    if action not in valid:
        raise HTTPException(status_code=400, detail=f"未知 action: {action}")
    new_status = valid[action]
    # FR-05：采集全局暂停时，resume/restart 不能先把 DB 改成 running 再被
    # scheduler 拒绝；在写库前直接 400，前端看到的状态和实际一致。
    # 不依赖 collector 是否存在：Web-only 容器没有浏览器，但调度器仍需被安全阀拦住。
    if action in {"resume", "restart"}:
        try:
            checker = getattr(
                getattr(container, "scheduler", None),
                "assert_global_collect_active",
                None,
            )
            if checker is not None:
                checker()
        except ResumeBlockedError as e:
            raise HTTPException(status_code=400, detail=str(e))
    container.repo.update_task_status(task_id, new_status, user_id=user_id)

    # scheduler 模式下实时唤醒/暂停/停止内存对象，避免"必须重启才生效"痛点
    # 纯 web 模式下 collector 为 None，跳过 scheduler 调用，仅 DB 写入已足够
    scheduler_note = "状态已写入数据库"
    if container.collector is not None:
        scheduler_note = await _dispatch_scheduler_action(container, action, task_id, user_id)

    return {
        "ok": True,
        "id": task_id,
        "status": new_status,
        "note": scheduler_note,
    }


# ============== FR-C3-5 演练一次（REQ-015） ==============

async def _resolve_dry_run_worker(
    container: Container, task_id: str, user_id: str
):
    """获取演练用的 TaskWorker

    优先复用 scheduler 内存中的 worker（浏览器已就绪）；
    纯 web 模式（collector=None 或任务未注册）构造一次性 worker，
    此时 buyer 为 None（with_browser=False），演练只覆盖搜索/评估段。
    """
    if container.collector is not None:
        handle = getattr(container.scheduler, "_workers", {}).get(task_id)
        if handle is not None:
            return handle.worker, True
    # DB 读取放到线程池，避免同步 SQLite IO 阻塞事件循环（保持本函数 async 语义）
    raw = await asyncio.to_thread(container.repo.get_task, task_id, user_id=user_id)
    if not raw or raw.get("status") != "running":
        return None, False
    worker = container.build_worker_from_raw_task(raw)
    return worker, False


def _check_dry_run_rate(task_id: str, now: float) -> None:
    """FR-C3-5 频率限制：同任务 ≥60s 间隔防风控；记账时间由调用方随后写入。"""
    last = _dry_run_last_triggered.get(task_id, 0.0)
    wait_left = _DRY_RUN_MIN_INTERVAL_SEC - (now - last)
    if wait_left > 0:
        raise HTTPException(
            status_code=429,
            detail=f"演练频率限制：同任务需间隔 {_DRY_RUN_MIN_INTERVAL_SEC:.0f} 秒，"
                   f"请 {int(wait_left) + 1} 秒后再试",
        )


async def _run_dry_run_pass(container: Container, worker: Any, from_scheduler: bool) -> None:
    if from_scheduler:
        # 与调度执行共用全局锁：避免演练与真实抢单并发开浏览器
        async with container.scheduler._run_lock:
            await worker.run_once()
    else:
        await worker.run_once()


async def _run_dry_run_job(container: Container, worker: Any, task_id: str,
                           from_scheduler: bool) -> None:
    """后台演练任务：临时强制 dry_run，收尾时恢复配置并释放互斥标记。"""
    # 临时覆盖 task.dry_run（无论任务配置如何，演练入口强制演练），
    # 执行完恢复原值，避免污染常驻 worker 的任务配置
    orig = worker.task.dry_run
    handle = container.scheduler._workers.get(task_id) if from_scheduler else None
    revision = handle.config_revision if handle is not None else None
    worker.task.dry_run = True
    try:
        await _run_dry_run_pass(container, worker, from_scheduler)
        logger.info(f"[Task {task_id}] 演练一轮完成")
    except Exception:  # noqa: BLE001
        logger.exception(f"[Task {task_id}] 演练执行异常")
    finally:
        if handle is None or handle.config_revision == revision:
            worker.task.dry_run = orig
        worker._dry_run_report_id = None
        _dry_run_running.discard(task_id)


@router.post("/{task_id}/dry-run")
async def trigger_dry_run(
    task_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """演练一次：立即执行一轮强制 dry_run 的任务全链路（后台执行）

    频率限制（FR-C3-5）：同任务 ≥60s 间隔防风控；同任务同时只允许一个演练。
    演练结果写事件时间线（stage=buy_dry_run）+ 演练报告订单（orders.type=dry_run）。
    """
    _check_task_ownership(container, task_id, request)
    user_id = getattr(request.state, "user_id", "default")
    now = time.monotonic()
    _check_dry_run_rate(task_id, now)
    if task_id in _dry_run_running:
        raise HTTPException(status_code=409, detail="该任务已有演练正在执行，请稍候")

    worker, from_scheduler = await _resolve_dry_run_worker(container, task_id, user_id)
    # worker 解析期间可能有并发请求穿过上面的互斥检查，这里复核一次，
    # 保持「同任务同时只允许一个演练」的原子性不变
    if task_id in _dry_run_running:
        raise HTTPException(status_code=409, detail="该任务已有演练正在执行，请稍候")
    if worker is None:
        raise HTTPException(
            status_code=400,
            detail="任务未运行或浏览器未就绪，无法演练（请先启动任务）",
        )

    _dry_run_last_triggered[task_id] = now
    _dry_run_running.add(task_id)

    # 演练 2.0（FR-11）：预生成 report_id，worker 收尾时按它落五步报告与截图目录
    from xianyu_hunter.modules import rehearsal as _rehearsal

    report_id = _rehearsal.new_report_id()
    worker._dry_run_report_id = report_id
    dry_run_task = asyncio.create_task(_run_dry_run_job(container, worker, task_id, from_scheduler))
    # 持有强引用，防止 task 被 GC 后演练中途消失；完成后自动移出集合
    _dry_run_tasks.add(dry_run_task)
    dry_run_task.add_done_callback(_dry_run_tasks.discard)
    note = "演练已触发：全链路（搜索→评估→抢单中止）后台执行中" if from_scheduler \
        else "演练已触发（当前为 Web 模式，仅覆盖搜索/评估段，抢单段需启动浏览器）"
    return {"ok": True, "id": task_id, "report_id": report_id, "message": note}


# ============== FR-20 模板克隆与批量配置编辑 ==============
class BatchEditBody(BaseModel):
    task_ids: list[str] = Field(..., min_length=1, max_length=200)
    updates: TaskUpdate = Field(default_factory=TaskUpdate)
    confirm_dangerous: bool = False


class BatchEditPreviewBody(BaseModel):
    task_ids: list[str] = Field(..., min_length=1, max_length=200)
    updates: TaskUpdate = Field(default_factory=TaskUpdate)


_BATCH_FIELD_LABELS = {
    "name": "任务名称", "keyword": "关键词", "min_price": "最低价", "max_price": "最高价",
    "max_publish_days": "发布天数", "mode": "任务模式", "region": "地区",
    "exclude_words": "排除词", "search_filters": "搜索筛选", "cron": "Cron",
    "use_cron": "Cron 模式", "interval_seconds": "执行间隔", "jitter_seconds": "抖动",
    "quiet_hours_start": "免打扰开始", "quiet_hours_end": "免打扰结束",
    "eval_threshold": "评估阈值", "ai_prompt": "评估提示词",
    "notify_bargain_only": "仅捡漏通知", "auto_buy_bargain_only": "仅捡漏下单",
    "dry_run": "演练模式", "search_config": "搜索覆盖", "price_config": "价格覆盖",
    "antidetect_config": "反检测覆盖", "eval_config": "评估覆盖",
}
_DANGEROUS_BATCH_FIELDS = {
    "mode", "notify_bargain_only", "auto_buy_bargain_only", "dry_run",
    "eval_threshold", "ai_prompt", "price_config", "eval_config",
}


def _batch_display_value(field: str, value: Any) -> Any:
    value = _decode_task_fields({field: value})[field]
    if field in ("use_cron", "notify_bargain_only", "auto_buy_bargain_only", "dry_run"):
        return bool(value) if value is not None else None
    return value


def _validate_batch_merge(task: dict[str, Any], updates: dict[str, Any]) -> None:
    merged = _decode_task_fields(task)
    merged.update(_decode_task_fields(updates))
    merged["name"] = merged.get("name") or merged.get("keyword") or ""
    if merged.get("min_price") is not None and merged.get("max_price") is not None:
        if merged["min_price"] > merged["max_price"]:
            raise ValueError("min_price 不能大于 max_price")
    TaskMode(merged.get("mode"))
    TaskCreate.model_validate({key: merged.get(key) for key in TaskCreate.model_fields})


def _batch_error_detail(exc: ValueError) -> str:
    if exc.args and isinstance(exc.args[0], list):
        return "; ".join(item.get("msg", str(item)) for item in exc.args[0])
    return str(exc)


def _batch_changes(task: dict[str, Any], updates: dict[str, Any],
                   dangerous_fields: list[str]) -> list[dict[str, Any]]:
    changes = []
    for field, raw_new in updates.items():
        if field not in _BATCH_FIELD_LABELS:
            continue
        old = _batch_display_value(field, task.get(field))
        new = _batch_display_value(field, raw_new)
        if old == new:
            continue
        dangerous = field in _DANGEROUS_BATCH_FIELDS
        if dangerous and field not in dangerous_fields:
            dangerous_fields.append(field)
        changes.append({
            "field": field, "label": _BATCH_FIELD_LABELS[field],
            "old": old, "new": new, "dangerous": dangerous,
        })
    return changes


def _preview_one_task(task_id: str, task: dict[str, Any] | None, user_id: str,
                      updates: dict[str, Any], dangerous_fields: list[str],
                      ) -> tuple[dict[str, Any] | None, dict[str, str] | None]:
    if task is None:
        return None, {"id": task_id, "message": _TASK_NOT_FOUND}
    if task.get("user_id") != user_id:
        return None, {"id": task_id, "message": _FORBIDDEN_TASK}
    try:
        _validate_batch_merge(task, updates)
    except ValueError as exc:
        return None, {"id": task_id, "message": _batch_error_detail(exc)}
    changes = _batch_changes(task, updates, dangerous_fields)
    return {
        "id": task_id, "name": task.get("name"), "keyword": task.get("keyword"),
        "status": task.get("status"), "updated_at": task["updated_at"].isoformat(),
        "changes": changes,
    }, None


def _build_batch_preview(
    body: BatchEditBody | BatchEditPreviewBody, request: Request, container: Container,
) -> dict[str, Any]:
    if "status" in body.updates.model_fields_set:
        raise HTTPException(status_code=400, detail="批量配置编辑不支持修改任务状态")
    updates = _normalize_task_updates(body.updates.model_dump(exclude_unset=True))
    user_id = getattr(request.state, "user_id", "default")
    tasks: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    dangerous_fields: list[str] = []
    for task_id in dict.fromkeys(body.task_ids):
        task = container.repo.get_task(task_id)
        preview, error = _preview_one_task(
            task_id, task, user_id, updates, dangerous_fields,
        )
        if error is not None:
            errors.append(error)
            continue
        if preview is not None:
            tasks.append(preview)
    return {
        "tasks": tasks, "errors": errors, "dangerous": bool(dangerous_fields),
        "dangerous_fields": dangerous_fields,
        "changed_count": sum(bool(item["changes"]) for item in tasks),
    }


@router.post("/batch-preview")
def preview_batch_edit(
    body: BatchEditPreviewBody,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    return _build_batch_preview(body, request, container)


@router.post("/batch-edit")
def apply_batch_edit(
    body: BatchEditBody,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    preview = _build_batch_preview(body, request, container)
    if preview["errors"]:
        raise HTTPException(status_code=409, detail=preview)
    if preview["dangerous"] and not body.confirm_dangerous:
        raise HTTPException(status_code=409, detail={**preview, "message": "危险字段修改需要确认"})
    updates = _normalize_task_updates(body.updates.model_dump(exclude_unset=True))
    changed_items = [item for item in preview["tasks"] if item["changes"]]
    if not changed_items:
        return {"ok": True, **preview, "updated_count": 0, "runtime_warnings": []}
    user_id = getattr(request.state, "user_id", "default")
    changes = [
        (item["id"], updates, item["updated_at"])
        for item in changed_items
    ]
    failures = container.repo.update_task_configs(changes, user_id=user_id)
    if failures:
        if any(reason == "forbidden" for reason in failures.values()):
            raise HTTPException(status_code=403, detail={"message": _FORBIDDEN_TASK, "errors": failures})
        raise HTTPException(status_code=409, detail={
            "message": "部分任务配置已变化，请刷新预览后重试",
            "errors": failures,
        })
    runtime_warnings = []
    scheduler = getattr(container, "scheduler", None)
    if scheduler is not None:
        for task_id, _, _ in changes:
            try:
                scheduler.update_task(task_id, updates)
            except Exception as exc:  # noqa: BLE001
                logger.warning("批量配置已写入但运行时热更新失败：task={} error={}", task_id, exc)
                runtime_warnings.append({"id": task_id, "message": str(exc)})
    return {
        "ok": True, **preview, "updated_count": len(changed_items),
        "runtime_warnings": runtime_warnings,
    }


# ============== F-03 任务批量控制 ==============
class BatchControlBody(BaseModel):
    """批量操作入参：task_ids + action

    action 取值与单任务 control 一致：pause / resume / stop / restart / delete
    - delete 走"软删除"路径：status='deleted'，与单任务 DELETE 行为对齐
    """
    task_ids: list[str] = Field(..., min_length=1, max_length=200)
    action: str = Field(..., description="pause/resume/stop/restart/delete")


@router.post("/batch-control")
def batch_control_tasks(
    body: BatchControlBody,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """批量控制任务（F-03）：N 个任务一次完成 1 个动作

    设计要点：
    - 不抛错"中断整批"：单个任务失败（如不存在/无权访问）只影响 successes/failures 计数，整体请求仍返回 200
    - 原因：用户选了 5 个任务，其中 1 个被别人删了，剩下 4 个必须还能成功
    - 失败原因存到 results[].reason，前端可下钻展示
    - 上限 200 个：避免前端"全选 1k 任务"瞬间打爆 DB
    - 多用户隔离：仅允许操作当前账号拥有的任务，越权任务记入 failures

    与单任务 control_task 的差异：
    - 批量操作仅改 DB status，不同步 scheduler 内存对象
    - 原因：批量调用 scheduler.pause/start 会串行 await N 次，N=200 时阻塞事件循环
    - scheduler 模式下批量暂停的任务会在下一轮 run_once 检测 status 时退出循环
    - 如需实时生效，前端应逐个调用单任务 control 端点
    """
    valid = {"pause": "paused", "resume": "running", "stop": "stopped", "restart": "running", "delete": "deleted"}
    if body.action not in valid:
        raise HTTPException(status_code=400, detail=f"未知 action: {body.action}")
    new_status = valid[body.action]
    user_id = getattr(request.state, "user_id", "default")
    successes: list[str] = []
    failures: list[dict[str, str]] = []
    for tid in body.task_ids:
        try:
            t = container.repo.get_task(tid)
            if not t:
                failures.append({"id": tid, "reason": "not_found"})
                continue
            # 多用户隔离：越权任务记入 failures，不中断整批
            if t.get("user_id") != user_id:
                logger.warning(
                    "批量操作越权拒绝：user={} task={} owner={}",
                    user_id, tid, t.get("user_id"),
                )
                failures.append({"id": tid, "reason": "forbidden"})
                continue
            if body.action == "delete":
                container.repo.delete_task_cascade(tid)
                container.repo.update_task_status(tid, "deleted", user_id=user_id)
                # 清理 scheduler 内存中该任务的冷却期记录
                try:
                    container.scheduler.drop_task_state(tid)
                except Exception:  # noqa: BLE001
                    pass
            else:
                container.repo.update_task_status(tid, new_status, user_id=user_id)
            successes.append(tid)
        except Exception as e:
            failures.append({"id": tid, "reason": str(e)[:120]})
    return {
        "ok": True,
        "action": body.action,
        "new_status": new_status,
        "success_count": len(successes),
        "failure_count": len(failures),
        "successes": successes,
        "failures": failures,
    }
