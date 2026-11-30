"""行动中心统一收件箱 API（FR-22）与动作卡 API（FR-23）

端点：
- GET  /api/v3/inbox              五类来源统一收口，按优先级分组，支持 type/read/priority 筛选
- POST /api/v3/inbox/read         批量标记已读（正文：{"ids": [动作卡 id]}）
- POST /api/v3/inbox/read_all     全部当前收件箱标记已读，并同步旧通知中心
- POST /api/v3/inbox/{item_id}/read 单条已读（前端点击卡片或“标记已读”）
- POST /api/v3/inbox/{item_id}/act  动作卡（批准/暂停/重试/演练/自愈/查看/调整提醒；危险动作二次确认）

动作卡执行失败返回 HTTP 200 + status=failed 的结构化回执，不把卡片关闭；
审计回放走 /api/v3/audit/{trace_id}。
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from xianyu_hunter.container import Container
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.services.action_cards import ActionCardService
from xianyu_hunter.web.services.action_inbox import (
    INBOX_PRIORITY_VALUES,
    INBOX_TYPE_VALUES,
    ActionInboxService,
    parse_types,
)
from xianyu_hunter.web.utils import owner_user_id

router = APIRouter(prefix="/api/v3/inbox", tags=["action-inbox"])

_MAX_BATCH = 200


class InboxActRequest(BaseModel):
    action: Literal["approve", "dry_run", "pause", "retry", "self_heal", "view", "adjust_alert"]
    confirm: bool = False
    confirmation_token: str | None = Field(default=None, max_length=128)
    request_id: str | None = Field(default=None, max_length=64)
    note: str | None = Field(default=None, max_length=500)


def _service(container: Container) -> ActionInboxService:
    return ActionInboxService(container.repo)


def _card_service(container: Container) -> ActionCardService:
    return ActionCardService(container)


def _validate_types(raw: list[str] | None) -> list[str]:
    types = parse_types(raw)
    unknown = [t for t in types if t not in INBOX_TYPE_VALUES]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"type 必须是 {'/'.join(INBOX_TYPE_VALUES)} 之一，收到：{','.join(unknown)}",
        )
    return types


@router.get("")
def list_inbox(
    request: Request,
    type: list[str] | None = Query(default=None, description="approval/price/account/execution/weekly，可重复或逗号分隔"),
    read: str | None = Query(default=None, description="unread / read / None(全部)"),
    priority: str | None = Query(default=None, description="critical/attention/normal/digest"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """统一收件箱：价格、账号、执行、审批、系统周报一次返回。"""
    types = _validate_types(type)
    if read is not None and read not in ("unread", "read"):
        raise HTTPException(status_code=400, detail="read 必须是 unread / read")
    if priority is not None and priority not in INBOX_PRIORITY_VALUES:
        raise HTTPException(
            status_code=400,
            detail=f"priority 必须是 {'/'.join(INBOX_PRIORITY_VALUES)} 之一",
        )
    user_id = owner_user_id(request)
    # FR-24：打开行动中心时顺手收口已到期的免打扰摘要（免打扰中不会提前）
    digest = getattr(container, "digest_service", None)
    if digest is not None:
        try:
            digest.flush_due(user_id)
        except Exception:  # noqa: BLE001
            # 摘要失败不能阻断收件箱主查询
            pass
    return _service(container).list(
        user_id,
        types=types,
        read_status=read,
        priority=priority,
        limit=limit,
        offset=offset,
    )


@router.post("/read")
def mark_read_batch(
    request: Request,
    payload: dict[str, Any] = Body(..., description='{"ids": ["动作卡 id"]}'),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """批量标记已读；updated 只数本次真正从未读变已读的行。"""
    raw_ids = payload.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=400, detail="ids 必须是非空数组")
    if len(raw_ids) > _MAX_BATCH:
        raise HTTPException(status_code=400, detail=f"单次最多处理 {_MAX_BATCH} 条")
    ids = [str(x).strip() for x in raw_ids if str(x).strip()]
    if not ids:
        raise HTTPException(status_code=400, detail="ids 不能为空")
    user_id = owner_user_id(request)
    return _service(container).mark_read(user_id, ids)


@router.post("/read_all")
def mark_all_read(
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """全部已读：只处理当前来源投影出来的卡片，同时清掉旧通知中心的未读角标。"""
    user_id = owner_user_id(request)
    return _service(container).mark_all_read(user_id)


@router.post("/{item_id}/read")
def mark_one_read(
    item_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """单条标记已读；不存在/已过期返回 404，避免前端把不存在当成功。"""
    user_id = owner_user_id(request)
    result = _service(container).mark_read(user_id, [item_id])
    if result["updated"] == 0 and result["notifications"] == 0:
        # 行可能已读但仍存在：读一次确认，已读返回幂等成功
        from sqlalchemy import select

        from xianyu_hunter.infra.db_models import ActionInboxRow

        with container.repo.engine.connect() as conn:
            row = conn.execute(
                select(ActionInboxRow).where(
                    ActionInboxRow.user_id == user_id,
                    ActionInboxRow.id == item_id,
                    ActionInboxRow.status == "open",
                )
            ).first()
        if row is None:
            raise HTTPException(status_code=404, detail="动作卡不存在或已关闭")
    return result


@router.post("/{item_id}/act")
async def act_on_inbox_item(
    item_id: str,
    request: Request,
    payload: InboxActRequest,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """动作卡：批准/演练/暂停/重试/自愈/查看。

    - 非查看动作第一次调用返回 confirmation_required；
    - 危险动作（批准、重试）额外返回一次性 confirmation_token，第二次提交须带 token；
    - 执行失败返回结构化 failed 回执且卡片保持 open/未读。
    """
    user_id = owner_user_id(request)
    try:
        return await _card_service(container).act(
            user_id,
            item_id,
            action=payload.action,
            confirm=payload.confirm,
            confirmation_token=payload.confirmation_token,
            request_id=payload.request_id,
            note=payload.note,
        )
    except ValueError as exc:
        message = str(exc)
        if "不存在或已关闭" in message:
            raise HTTPException(status_code=404, detail=message) from exc
        raise HTTPException(status_code=400, detail=message) from exc
