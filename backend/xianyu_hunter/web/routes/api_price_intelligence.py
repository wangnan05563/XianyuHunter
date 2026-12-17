from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from xianyu_hunter.container import Container
from xianyu_hunter.modules.evidence_card import EvidenceCardService
from xianyu_hunter.modules.price_intelligence import PriceIntelligenceService
from xianyu_hunter.modules.price_watch import (
    _valid_threshold,
    get_task_drop_threshold,
)
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.utils import owner_user_id

router = APIRouter(prefix="/api/v3/price-intelligence", tags=["price-intelligence"])


_ERR_TASK_NOT_FOUND = '任务不存在'

class AlertConfigUpdate(BaseModel):
    threshold: float | None = Field(..., ge=0, lt=1)


def _owned_task_and_link(
    container: Container,
    request: Request,
    task_id: str,
    item_id: str,
) -> tuple[str, dict, dict]:
    """同时校验任务与商品关联归属，避免跨用户读写任务-商品配置。"""
    user_id = owner_user_id(request)
    task = container.repo.get_task(task_id, user_id=user_id)
    if task is None:
        raise HTTPException(status_code=404, detail=_ERR_TASK_NOT_FOUND)
    link = container.repo.get_item_task_link(task_id, item_id, user_id=user_id)
    if link is None:
        raise HTTPException(status_code=404, detail="商品未关联到该任务")
    return user_id, task, link


def _alert_config_payload(
    item_id: str,
    task_id: str,
    item_threshold: float | None,
    task_threshold: float | None,
) -> dict[str, Any]:
    normalized_item = _valid_threshold(item_threshold)
    if normalized_item is not None:
        effective = normalized_item
        source = "item"
    elif task_threshold is not None:
        effective = task_threshold
        source = "task"
    else:
        effective = 0.0
        source = "default"
    return {
        "item_id": item_id,
        "task_id": task_id,
        "item_threshold": normalized_item,
        "task_threshold": task_threshold,
        "effective_threshold": effective,
        "source": source,
    }


@router.get("/{item_id}/alert-config")
def get_price_alert_config(
    item_id: str,
    request: Request,
    task_id: str = Query(..., description="任务 ID（降价覆盖按任务-商品维度保存）"),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    user_id, _task, link = _owned_task_and_link(container, request, task_id, item_id)
    return _alert_config_payload(
        item_id,
        task_id,
        link.get("price_drop_threshold"),
        get_task_drop_threshold(container.repo, task_id, user_id=user_id),
    )


@router.put("/{item_id}/alert-config")
def update_price_alert_config(
    item_id: str,
    body: AlertConfigUpdate,
    request: Request,
    task_id: str = Query(..., description="任务 ID（降价覆盖按任务-商品维度保存）"),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    user_id, _task, _link = _owned_task_and_link(container, request, task_id, item_id)
    updated = container.repo.set_item_price_drop_threshold(
        task_id,
        item_id,
        body.threshold,
        user_id=user_id,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="商品未关联到该任务")
    link = container.repo.get_item_task_link(task_id, item_id, user_id=user_id) or {}
    return _alert_config_payload(
        item_id,
        task_id,
        link.get("price_drop_threshold"),
        get_task_drop_threshold(container.repo, task_id, user_id=user_id),
    )


@router.get("/{item_id}")
def price_intelligence(
    item_id: str,
    request: Request,
    days: int = Query(30, description="回看天数，仅支持 7/30/90"),
    task_id: str | None = Query(None, description="用于读取任务价格上限作为心理价"),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    if days not in (7, 30, 90):
        raise HTTPException(status_code=422, detail="days 仅支持 7/30/90")
    user_id = getattr(request.state, "user_id", None)
    task = None
    if task_id:
        task = container.repo.get_task(task_id, user_id=user_id)
        if task is None:
            raise HTTPException(status_code=404, detail=_ERR_TASK_NOT_FOUND)
    return PriceIntelligenceService(container.repo).build(
        item_id,
        days=days,
        user_id=user_id,
        task=task,
    )


@router.get("/{item_id}/evidence-card")
def price_evidence_card(
    item_id: str,
    request: Request,
    days: int = Query(30, description="回看天数，仅支持 7/30/90"),
    task_id: str | None = Query(None, description="任务 ID（深链与心理价按任务维度取）"),
    fmt: str | None = Query(None, alias="format", description="md=直接返回可复制的 Markdown 文本"),
    container: Container = Depends(get_container),
) -> Any:
    """FR-09 价格证据卡：白名单字段 + Markdown 渲染，不含账号/Cookie/地址。"""
    if days not in (7, 30, 90):
        raise HTTPException(status_code=422, detail="days 仅支持 7/30/90")
    user_id = getattr(request.state, "user_id", None)
    task = None
    if task_id:
        task = container.repo.get_task(task_id, user_id=user_id)
        if task is None:
            raise HTTPException(status_code=404, detail=_ERR_TASK_NOT_FOUND)
    result = EvidenceCardService(container.repo).build(
        item_id,
        days=days,
        user_id=user_id,
        task=task,
    )
    if fmt == "md":
        return PlainTextResponse(result["markdown"], media_type="text/markdown; charset=utf-8")
    if fmt not in (None, "json"):
        raise HTTPException(status_code=422, detail="format 仅支持 json/md")
    return result
