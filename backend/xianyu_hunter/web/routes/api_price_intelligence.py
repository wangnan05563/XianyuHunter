from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from xianyu_hunter.container import Container
from xianyu_hunter.modules.price_intelligence import PriceIntelligenceService
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/v3/price-intelligence", tags=["price-intelligence"])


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
            raise HTTPException(status_code=404, detail="任务不存在")
    return PriceIntelligenceService(container.repo).build(
        item_id,
        days=days,
        user_id=user_id,
        task=task,
    )
