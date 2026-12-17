"""行动中心动作卡与审计（FR-23）

设计边界：
- 动作卡不是「再发一条消息」，而是把收件箱条目直接转换成一次服务端动作；
- 每个动作先返回确认状态（危险动作还要二次确认令牌），确认后才执行并写审计；
- 执行失败只写审计，不把 action_inbox 行置为 acted/已读——失败不丢通知；
- 「查看」也走同一入口并落审计，前端只负责按回执里的 deep_link 跳转。

动作与既有能力的复用关系：
- approve / dry_run（审批卡）复用 /api/opportunities/batch 的服务端检查与审计；
- pause / retry 复用 /api/tasks/{id}/control 的任务归属校验与调度器操作；
- dry_run（执行卡）复用 /api/tasks/{id}/dry-run 的后台演练；
- self_heal 复用 unified health 的自动修复链路（不自造第二套 Cookie 修复逻辑）。
"""
from __future__ import annotations

import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from xianyu_hunter.infra.db_models import (
    ActionAuditRow,
    ActionInboxRow,
    ItemRow,
    OrderRow,
    TaskRow,
    _utcnow,
)
from xianyu_hunter.infra.repository import Repository

CONFIRM_TTL = timedelta(minutes=10)

_ACTION_META: dict[str, dict[str, Any]] = {
    "approve": {"label": "批准执行", "danger": True, "confirmation": "double", "close": True},
    "dry_run": {"label": "发起演练", "danger": False, "confirmation": "single", "close": False},
    "pause": {"label": "暂停任务", "danger": False, "confirmation": "single", "close": False},
    "retry": {"label": "重试任务", "danger": True, "confirmation": "double", "close": True},
    "self_heal": {"label": "一键自愈", "danger": False, "confirmation": "single", "close": False},
    "view": {"label": "查看", "danger": False, "confirmation": "none", "close": False},
    # FR-08：行动中心「调整提醒」直达该商品的阈值覆盖面板，动作本身只是导航，不改卡片状态。
    "adjust_alert": {"label": "调整提醒", "danger": False, "confirmation": "none", "close": False},
}

_VIEW_LABEL = {
    "approval": "查看机会",
    "price": "查看价格",
    "account": "查看诊断",
    "execution": "查看报告",
    "weekly": "打开周报",
}

_STATUS_LABEL = {
    "awaiting_confirmation": "等待二次确认",
    "in_progress": "执行中",
    "success": "成功",
    "failed": "失败",
    "rejected": "已拒绝",
}

_TERMINAL = {"success", "failed", "rejected"}
_SENSITIVE_KEY_PARTS = ("token", "secret", "cookie", "password", "authorization")


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    dt = _as_utc(value)
    return dt.isoformat(timespec="seconds") if dt else None


def _now_naive() -> datetime:
    return _utcnow().replace(tzinfo=None)


def _resolve_task_id(repo: Repository, user_id: str, row: ActionInboxRow) -> str | None:
    """从卡片指向的原始事实里找任务 id；找不到就禁用依赖任务的动作。"""
    try:
        with repo.engine.connect() as conn:
            if row.ref_type == "opportunity" and row.ref_id:
                task_id = conn.execute(
                    select(ItemRow.task_id).where(
                        ItemRow.id == row.ref_id, ItemRow.user_id == user_id,
                    )
                ).scalar()
                return str(task_id) if task_id else None
            if row.ref_type == "order" and row.ref_id:
                task_id = conn.execute(
                    select(OrderRow.task_id).where(
                        OrderRow.id == row.ref_id, OrderRow.user_id == user_id,
                    )
                ).scalar()
                return str(task_id) if task_id else None
    except Exception:  # noqa: BLE001 - 动作卡降级：查不到任务只禁用部分按钮，不阻断列表
        return None
    return None


def _task_status(repo: Repository, user_id: str, task_id: str | None) -> str | None:
    if not task_id:
        return None
    try:
        with repo.engine.connect() as conn:
            return conn.execute(
                select(TaskRow.status).where(
                    TaskRow.id == task_id, TaskRow.user_id == user_id,
                )
            ).scalar()
    except Exception:  # noqa: BLE001
        return None


def _card(
    action: str,
    *,
    enabled: bool = True,
    disabled_reason: str | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    meta = _ACTION_META[action]
    return {
        "action": action,
        "label": label or meta["label"],
        "danger": bool(meta["danger"]),
        "confirmation": meta["confirmation"],
        "requires_confirmation": meta["confirmation"] != "none",
        "enabled": enabled,
        "disabled_reason": disabled_reason,
    }


def _approval_cards(row: ActionInboxRow) -> list[dict[str, Any]]:
    ref_ok = bool(row.ref_id)
    return [
        _card("approve", enabled=ref_ok,
              disabled_reason=None if ref_ok else "缺少机会引用，无法批准"),
        _card("dry_run", enabled=ref_ok,
              disabled_reason=None if ref_ok else "缺少机会引用，无法演练"),
        _card("view", label=_VIEW_LABEL["approval"]),
    ]


def _execution_cards(task_id: str | None, status: str | None) -> list[dict[str, Any]]:
    task_ok = bool(task_id and status != "deleted")
    running = bool(task_id and status == "running")
    return [
        _card("retry", enabled=task_ok,
              disabled_reason=None if task_ok else "该订单未关联可重试的任务"),
        _card("pause", enabled=running,
              disabled_reason=None if running else "任务当前不在运行中"),
        _card("dry_run", enabled=running,
              disabled_reason=None if running else "任务未运行，先启动任务再演练"),
        _card("view", label=_VIEW_LABEL["execution"]),
    ]


def _price_cards(row: ActionInboxRow) -> list[dict[str, Any]]:
    # FR-08：降价卡片除了查看价格趋势，还应能就地调整阈值。
    link_ok = bool(row.deep_link)
    return [
        _card("adjust_alert", enabled=link_ok,
              disabled_reason=None if link_ok else "缺少商品引用，无法调整提醒"),
        _card("view", label=_VIEW_LABEL["price"]),
    ]


def build_action_cards(repo: Repository, row: ActionInboxRow) -> list[dict[str, Any]]:
    """按卡片类型生成可用动作；按钮是否可用与「事实是否存在」强绑定。"""
    if row.type == "approval":
        return _approval_cards(row)
    if row.type == "execution":
        task_id = _resolve_task_id(repo, row.user_id, row)
        status = _task_status(repo, row.user_id, task_id)
        return _execution_cards(task_id, status)
    if row.type == "account":
        return [_card("self_heal"), _card("view", label=_VIEW_LABEL["account"])]
    if row.type == "price":
        return _price_cards(row)
    return [_card("view", label=_VIEW_LABEL.get(row.type, "查看"))]


def _mapping_obj(conn: Any, statement: Any) -> Any | None:
    """Core Connection 执行 ORM select 返回的是列 Row，不是实体；转成属性对象。

    Repository 只暴露 Engine/Connection，没有 Session，直接
    `scalar_one_or_none()` 会拿到第一列（id）而不是模型实例。动作卡服务用
    SimpleNamespace 读取字段即可，不引入额外 Session 生命周期。
    """
    mapping = conn.execute(statement).mappings().one_or_none()
    return SimpleNamespace(**mapping) if mapping else None


def _card_map(repo: Repository, row: ActionInboxRow) -> dict[str, dict[str, Any]]:
    return {card["action"]: card for card in build_action_cards(repo, row)}


def _sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if any(part in str(key).lower() for part in _SENSITIVE_KEY_PARTS):
                out[key] = "[已脱敏]"
            else:
                out[key] = _sanitize(item)
        return out
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    return value


class ActionCardService:
    """动作卡的确认、执行、审计与幂等入口。"""

    def __init__(self, container: Any):
        self.container = container
        self.repo: Repository = container.repo

    def _existing_audit_flow(
        self, existing: ActionAuditRow | None, action: str,
        confirm: bool, confirmation_token: str | None,
    ) -> tuple[ActionAuditRow | None, dict[str, Any] | None]:
        """处理已有审计行：复用/幂等/校验令牌；返回 (可继续执行的 audit, 提前返回响应)。"""
        if existing is None:
            return None, None
        if existing.action != action:
            raise ValueError("request_id 已用于其他动作，请更换请求编号")
        if existing.status in _TERMINAL or existing.status == "in_progress":
            return None, self._response(existing, idempotent=True)
        if existing.status == "awaiting_confirmation":
            if not confirm:
                return None, self._confirmation_response(existing, reused=True)
            self._validate_token(existing, confirmation_token)
            return existing, None
        return None, None

    def _new_audit_flow(
        self, user_id: str, row: ActionInboxRow, action: str, card: dict[str, Any],
        request_id: str, note: str | None, confirm: bool,
    ) -> tuple[ActionAuditRow | None, dict[str, Any] | None]:
        """新建审计行：危险动作按确认等级返回确认响应或要求二次令牌。"""
        if not confirm and card["confirmation"] != "none":
            if card["confirmation"] == "double":
                audit = self._create_audit(
                    user_id, row, action, card, request_id, note,
                    status="awaiting_confirmation",
                    confirm_token=secrets.token_urlsafe(24),
                    expires_at=_now_naive() + CONFIRM_TTL,
                )
                return None, self._confirmation_response(audit)
            return None, {
                "ok": False,
                "status": "confirmation_required",
                "requires_confirmation": True,
                "confirmation_level": card["confirmation"],
                "confirmation_token": None,
                "expires_at": None,
                "trace_id": None,
                "action": action,
                "action_label": card["label"],
                "item_id": row.id,
                "message": "该动作需要确认后才能执行。",
            }
        if card["confirmation"] == "double":
            raise ValueError("危险动作需要先获取二次确认令牌，请先以 confirm=false 发起确认")
        audit = self._create_audit(
            user_id, row, action, card, request_id, note, status="in_progress",
        )
        return audit, None

    def _promote_audit(self, audit: ActionAuditRow) -> None:
        """危险动作的令牌可能来自另一条并发请求；执行前再次校准归属与动作。"""
        if audit.status == "in_progress":
            return
        with self.repo.engine.begin() as conn:
            conn.execute(
                update(ActionAuditRow)
                .where(ActionAuditRow.id == audit.id, ActionAuditRow.status == "awaiting_confirmation")
                .values(status="in_progress", confirm_token=None)
            )
        audit.status = "in_progress"

    async def _execute_audited(
        self, row: ActionInboxRow, action: str, user_id: str,
        request_id: str, note: str | None,
    ) -> dict[str, Any]:
        task_id = _resolve_task_id(self.repo, user_id, row)
        try:
            result = await self._execute(row, action, user_id, request_id, note, task_id)
        except Exception as exc:  # noqa: BLE001 - 动作失败必须转成审计回执，不能吞掉通知
            result = {
                "ok": False,
                "outcome": "failed",
                "message": getattr(exc, "detail", None) or f"动作执行失败：{type(exc).__name__}: {exc}",
                "error_code": "action_execution_failed",
                "error": str(exc),
            }
        if not isinstance(result, dict):
            result = {"ok": False, "outcome": "failed", "message": "动作没有返回结果"}
        return result

    def _finalize_act(
        self, audit: ActionAuditRow, row: ActionInboxRow, user_id: str,
        action: str, result: dict[str, Any],
    ) -> dict[str, Any]:
        ok = bool(result.get("ok"))
        closes = bool(result.pop("closes_item", _ACTION_META[action]["close"]))
        status = "success" if ok else "failed"
        message = str(result.get("message") or ("动作已执行" if ok else "动作执行失败"))
        finished_at = _now_naive()
        stored = self._finish_audit(
            audit_id=audit.id,
            status=status,
            result=result,
            error_code=None if ok else str(result.get("error_code") or "action_failed"),
            error_message=None if ok else message,
            finished_at=finished_at,
        )
        self._apply_inbox_effect(
            user_id=user_id, item_id=row.id, ok=ok, closes=closes, finished_at=finished_at,
        )
        return self._response(stored, message_override=message, item_status=(
            "acted" if ok and closes else "open"
        ))

    async def act(
        self,
        user_id: str,
        item_id: str,
        *,
        action: str,
        confirm: bool = False,
        confirmation_token: str | None = None,
        request_id: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        from xianyu_hunter.web.services.action_inbox import ActionInboxService

        if action not in _ACTION_META:
            raise ValueError(f"未知动作：{action}")
        request_id = (request_id or uuid4().hex).strip()[:64]
        if not request_id:
            raise ValueError("request_id 不能为空")

        # 读之前先同步一次来源，保证按 id 查得到最新投影；动作执行后来源变化也不会
        # 把刚处理的卡片重新变回未读（action_inbox 的 status/read_at 会保留）。
        ActionInboxService(self.repo).sync(user_id)
        row = self._load_open_row(user_id, item_id)
        if row is None:
            raise ValueError("动作卡不存在或已关闭")

        card = _card_map(self.repo, row).get(action)
        if card is None:
            raise ValueError(f"动作 {action} 不适用于「{row.type}」类型的卡片")
        if not card["enabled"]:
            raise ValueError(card["disabled_reason"] or "当前动作不可用")

        existing = self._load_audit_by_request(user_id, request_id)
        audit, early = self._existing_audit_flow(existing, action, confirm, confirmation_token)
        if early is not None:
            return early
        if audit is None:
            audit, early = self._new_audit_flow(
                user_id, row, action, card, request_id, note, confirm,
            )
            if early is not None:
                return early
        self._promote_audit(audit)
        result = await self._execute_audited(row, action, user_id, request_id, note)
        return self._finalize_act(audit, row, user_id, action, result)

    # ---------- 查询 ----------

    def _load_open_row(self, user_id: str, item_id: str) -> ActionInboxRow | None:
        with self.repo.engine.connect() as conn:
            return _mapping_obj(conn, select(ActionInboxRow).where(
                ActionInboxRow.user_id == user_id,
                ActionInboxRow.id == item_id,
                ActionInboxRow.status == "open",
            ))

    def _load_audit_by_request(self, user_id: str, request_id: str) -> ActionAuditRow | None:
        with self.repo.engine.connect() as conn:
            return _mapping_obj(conn, select(ActionAuditRow).where(
                ActionAuditRow.user_id == user_id,
                ActionAuditRow.request_id == request_id,
            ))

    def get_audit(self, user_id: str, trace_id: str) -> dict[str, Any] | None:
        with self.repo.engine.connect() as conn:
            row = _mapping_obj(conn, select(ActionAuditRow).where(
                ActionAuditRow.trace_id == trace_id,
                ActionAuditRow.user_id == user_id,
            ))
        if row is None:
            return None
        payload = self._load_json(row.payload_json)
        result = self._load_json(row.result_json)
        return {
            "trace_id": row.trace_id,
            "action": row.action,
            "action_label": row.action_label,
            "status": row.status,
            "status_label": _STATUS_LABEL.get(row.status, row.status),
            "confirmation_level": row.confirmation_level,
            "item_id": row.item_id,
            "item_key": row.item_key,
            "item_type": row.item_type,
            "payload": _sanitize(payload),
            "result": _sanitize(result),
            "error_code": row.error_code,
            "error_message": row.error_message,
            "started_at": _iso(row.started_at),
            "finished_at": _iso(row.finished_at),
            "redacted": True,
        }

    # ---------- 审计写入 ----------

    def _create_audit(
        self,
        user_id: str,
        row: ActionInboxRow,
        action: str,
        card: dict[str, Any],
        request_id: str,
        note: str | None,
        *,
        status: str,
        confirm_token: str | None = None,
        expires_at: datetime | None = None,
    ) -> ActionAuditRow:
        now = _now_naive()
        audit = ActionAuditRow(
            id=uuid4().hex,
            trace_id=uuid4().hex,
            user_id=user_id,
            item_id=row.id,
            item_key=row.item_key,
            item_type=row.type,
            action=action,
            action_label=card["label"],
            status=status,
            confirmation_level=card["confirmation"],
            request_id=request_id,
            confirm_token=confirm_token,
            expires_at=expires_at,
            payload_json=json.dumps({
                "note": note,
                "item_title": row.title,
                "ref_type": row.ref_type,
                "ref_id": row.ref_id,
            }, ensure_ascii=False),
            result_json="{}",
            started_at=now,
            created_at=now,
        )
        try:
            with self.repo.engine.begin() as conn:
                conn.execute(ActionAuditRow.__table__.insert().values(**{
                    c.name: getattr(audit, c.name) for c in ActionAuditRow.__table__.columns
                }))
        except IntegrityError:
            # 并发同 request_id：以先写入者为准，后续请求直接幂等返回。
            existing = self._load_audit_by_request(user_id, request_id)
            if existing is None:
                raise
            return existing
        return audit

    def _finish_audit(
        self,
        *,
        audit_id: str,
        status: str,
        result: dict[str, Any],
        error_code: str | None,
        error_message: str | None,
        finished_at: datetime,
    ) -> ActionAuditRow:
        with self.repo.engine.begin() as conn:
            conn.execute(
                update(ActionAuditRow)
                .where(ActionAuditRow.id == audit_id)
                .values(
                    status=status,
                    confirm_token=None,
                    result_json=json.dumps(_sanitize(result), ensure_ascii=False),
                    error_code=error_code,
                    error_message=error_message,
                    finished_at=finished_at,
                )
            )
            row = _mapping_obj(
                conn, select(ActionAuditRow).where(ActionAuditRow.id == audit_id)
            )
        return row

    def _apply_inbox_effect(
        self,
        *,
        user_id: str,
        item_id: str,
        ok: bool,
        closes: bool,
        finished_at: datetime,
    ) -> None:
        """成功才动卡片；失败保持 open 且不写 read_at，保证失败不丢通知。"""
        if not ok:
            return
        values: dict[str, Any] = {"read_at": finished_at, "updated_at": finished_at}
        if closes:
            values["status"] = "acted"
            values["acted_at"] = finished_at
        with self.repo.engine.begin() as conn:
            conn.execute(
                update(ActionInboxRow)
                .where(
                    ActionInboxRow.user_id == user_id,
                    ActionInboxRow.id == item_id,
                    ActionInboxRow.status == "open",
                )
                .values(**values)
            )

    # ---------- 确认令牌 ----------

    def _validate_token(self, audit: ActionAuditRow, token: str | None) -> None:
        if not token or not audit.confirm_token:
            raise ValueError("危险动作缺少二次确认令牌")
        if not hmac.compare_digest(str(token), str(audit.confirm_token)):
            raise ValueError("二次确认令牌与本次动作不匹配")
        expires = _as_utc(audit.expires_at)
        if expires is not None and expires < _utcnow():
            raise ValueError("二次确认令牌已过期，请重新发起确认")

    def _confirmation_response(self, audit: ActionAuditRow, reused: bool = False) -> dict[str, Any]:
        return {
            "ok": False,
            "status": "confirmation_required",
            "requires_confirmation": True,
            "confirmation_level": "double",
            "confirmation_token": audit.confirm_token,
            "expires_at": _iso(audit.expires_at),
            "trace_id": audit.trace_id,
            "action": audit.action,
            "action_label": audit.action_label,
            "item_id": audit.item_id,
            "message": (
                "危险动作需要在确认令牌后再执行；请核对卡片描述后提交第二次确认。"
                if not reused else
                "已复用同一次确认请求；请在令牌有效期内提交第二次确认。"
            ),
            "audit_url": f"/api/v3/audit/{audit.trace_id}",
        }

    # ---------- 执行 ----------

    @staticmethod
    def _fake_request(user_id: str) -> Any:
        return SimpleNamespace(state=SimpleNamespace(user_id=user_id))

    async def _execute(
        self,
        row: ActionInboxRow,
        action: str,
        user_id: str,
        request_id: str,
        note: str | None,
        task_id: str | None,
    ) -> dict[str, Any]:
        if action == "view":
            return self._view(row)
        if action == "adjust_alert":
            return self._adjust_alert(row)
        if action == "approve":
            return self._approve(row, user_id, request_id, note)
        if action == "dry_run":
            if row.type == "approval":
                return self._dry_run_opportunity(row, user_id, request_id, note)
            return await self._dry_run_task(task_id, user_id)
        if action == "pause":
            return await self._control_task(task_id, user_id, "pause")
        if action == "retry":
            return await self._control_task(task_id, user_id, "restart")
        if action == "self_heal":
            return await self._self_heal(user_id)
        return {"ok": False, "message": f"未实现的动作：{action}", "error_code": "action_not_implemented"}

    @staticmethod
    def _view(row: ActionInboxRow) -> dict[str, Any]:
        return {
            "ok": True,
            "outcome": "navigate",
            "message": "已打开查看入口。",
            "deep_link": row.deep_link or "/inbox",
            "closes_item": False,
        }

    @staticmethod
    def _adjust_alert(row: ActionInboxRow) -> dict[str, Any]:
        """FR-08：把用户送到证据卡并自动展开该商品的降价提醒面板。"""
        link = row.deep_link or "/items"
        if "alert=1" not in link:
            link = f"{link}{'&' if '?' in link else '?'}alert=1"
        return {
            "ok": True,
            "outcome": "navigate",
            "message": "已打开该商品的降价提醒设置。",
            "deep_link": link,
            "closes_item": False,
        }

    def _approve(
        self, row: ActionInboxRow, user_id: str, request_id: str, note: str | None,
    ) -> dict[str, Any]:
        return self._opportunity_batch(row, user_id, request_id, note, "approve")

    def _dry_run_opportunity(
        self, row: ActionInboxRow, user_id: str, request_id: str, note: str | None,
    ) -> dict[str, Any]:
        return self._opportunity_batch(row, user_id, request_id, note, "dry_run")

    def _opportunity_batch(
        self,
        row: ActionInboxRow,
        user_id: str,
        request_id: str,
        note: str | None,
        action: str,
    ) -> dict[str, Any]:
        if not row.ref_id:
            return {"ok": False, "message": "卡片缺少机会引用，无法执行。", "error_code": "missing_ref"}

        from xianyu_hunter.web.routes.api_opportunities import (
            OpportunityBatchRequest,
            batch_decide,
        )

        payload = OpportunityBatchRequest(
            action=action,
            item_ids=[row.ref_id],
            confirm=True,
            note=note,
            request_id=f"{request_id}-{action}"[:64],
        )
        res = batch_decide(payload, self._fake_request(user_id), self.container)
        first = (res.get("items") or [{}])[0]
        if res.get("status") == "applied":
            return {
                "ok": True,
                "outcome": "approved" if action == "approve" else "dry_run_registered",
                "message": res.get("message") or "动作已执行。",
                "batch_id": res.get("batch_id"),
                "checks": first.get("checks"),
                "closes_item": action == "approve",
            }
        failed_checks = [c for c in (first.get("checks") or []) if c.get("status") == "fail"]
        return {
            "ok": False,
            "outcome": "rejected",
            "message": res.get("message") or "服务端检查未通过，动作未执行。",
            "error_code": "server_checks_failed",
            "checks": first.get("checks"),
            "failed_checks": failed_checks,
            "closes_item": False,
        }

    async def _dry_run_task(self, task_id: str | None, user_id: str) -> dict[str, Any]:
        if not task_id:
            return {"ok": False, "message": "该卡片未关联任务，无法演练。", "error_code": "missing_task"}
        from xianyu_hunter.web.routes.api_tasks import trigger_dry_run

        res = await trigger_dry_run(task_id, self._fake_request(user_id), self.container)
        return {
            "ok": bool(res.get("ok")),
            "outcome": "dry_run_triggered",
            "message": res.get("message") or "演练已触发。",
            "task_id": task_id,
            "closes_item": False,
        }

    async def _control_task(self, task_id: str | None, user_id: str, action: str) -> dict[str, Any]:
        if not task_id:
            return {"ok": False, "message": "该卡片未关联任务，无法执行任务动作。", "error_code": "missing_task"}
        from xianyu_hunter.web.routes.api_tasks import control_task

        res = await control_task(task_id, self._fake_request(user_id), action, self.container)
        return {
            "ok": bool(res.get("ok")),
            "outcome": "task_paused" if action == "pause" else "task_restarted",
            "message": res.get("note") or ("已暂停任务。" if action == "pause" else "已重试任务。"),
            "task_id": task_id,
            "task_status": res.get("status"),
            "closes_item": action == "restart",
        }

    async def _self_heal(self, user_id: str) -> dict[str, Any]:
        from xianyu_hunter.web.services.cookie_status import evaluate_unified_health

        health = await evaluate_unified_health(user_id)
        status = str(health.get("status") or "unknown")
        if health.get("self_healed"):
            return {
                "ok": True,
                "outcome": "self_healed",
                "message": "已自动修复登录态；请查看诊断确认健康度。",
                "health_status": status,
                "closes_item": False,
            }
        if status == "healthy":
            return {
                "ok": True,
                "outcome": "already_healthy",
                "message": "登录态当前健康，无需修复。",
                "health_status": status,
                "closes_item": False,
            }
        return {
            "ok": False,
            "outcome": "self_heal_unavailable",
            "message": "未能自动修复，请按诊断引导重新登录或导入 Cookie。",
            "error_code": "self_heal_unavailable",
            "health_status": status,
            "actions": health.get("actions") or [],
            "closes_item": False,
        }

    # ---------- 响应 ----------

    @staticmethod
    def _load_json(raw: str | None) -> dict[str, Any]:
        if not raw:
            return {}
        try:
            value = json.loads(raw)
            return value if isinstance(value, dict) else {"value": value}
        except (TypeError, ValueError):
            return {"raw": raw}

    def _response(
        self,
        audit: ActionAuditRow,
        *,
        idempotent: bool = False,
        message_override: str | None = None,
        item_status: str | None = None,
    ) -> dict[str, Any]:
        result = self._load_json(audit.result_json)
        ok = audit.status == "success"
        message = message_override or result.get("message") or audit.error_message or _STATUS_LABEL.get(audit.status, audit.status)
        return {
            "ok": ok,
            "status": audit.status,
            "status_label": _STATUS_LABEL.get(audit.status, audit.status),
            "requires_confirmation": False,
            "trace_id": audit.trace_id,
            "request_id": audit.request_id,
            "action": audit.action,
            "action_label": audit.action_label,
            "item_id": audit.item_id,
            "message": message,
            "result": _sanitize(result),
            "error_code": audit.error_code,
            "item_status": item_status,
            "idempotent": idempotent,
            "audit_url": f"/api/v3/audit/{audit.trace_id}",
            "finished_at": _iso(audit.finished_at),
        }
