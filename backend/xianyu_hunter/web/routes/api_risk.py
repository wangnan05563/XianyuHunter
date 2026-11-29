"""全局运行暂停 API（FR-05）

端点：
- GET  /api/v3/risk/status  三通道（采集/评估/执行）暂停状态，供顶栏、账号页、任务页共用
- POST /api/v3/risk/pause   应用暂停/恢复变更；恢复必须二次确认，暂停必须写原因

为什么使用 POST /pause 同时承载暂停与恢复：
- 前端面板一次可能切多个开关，单事务应用避免“采集已恢复、执行还在停”的中间态；
- 恢复的二次确认在服务端也校验一次，不能只依赖前端弹窗——直接调 API 也必须带 confirm。

已提交平台订单的语义：执行暂停只阻止新的 buy 尝试，不修改已有订单状态；
因此这里没有“取消订单”的副作用，也不会返回任何订单。
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from xianyu_hunter.container import Container
from xianyu_hunter.modules.risk_guard import (
    RISK_SCOPES,
    SCOPE_DESCRIPTIONS,
    SCOPE_LABELS,
    PauseChange,
)
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/v3/risk", tags=["risk"])


class RiskPauseChange(BaseModel):
    scope: Literal["collect", "evaluate", "execute"]
    paused: bool


class RiskPauseRequest(BaseModel):
    changes: list[RiskPauseChange] = Field(..., min_length=1, max_length=3)
    reason: str = Field(default="", max_length=200)
    confirm: bool = False


def _guard(container: Container) -> Any:
    guard = getattr(container, "risk_guard", None)
    if guard is None:
        # 兼容测试/旧容器：没有显式装配时按 Repository 惰性构造，避免 500。
        from xianyu_hunter.modules.risk_guard import RiskGuard

        guard = RiskGuard(
            repo=container.repo,
            event_bus=getattr(container, "event_bus", None),
        )
        setattr(container, "risk_guard", guard)
    return guard


@router.get("/status")
def get_risk_status(container: Container = Depends(get_container)) -> dict[str, Any]:
    return {
        "status": "ok",
        "risk": _guard(container).status(),
        "scopes": [
            {
                "scope": scope,
                "label": SCOPE_LABELS[scope],
                "description": SCOPE_DESCRIPTIONS[scope],
            }
            for scope in RISK_SCOPES
        ],
    }


@router.post("/pause")
def pause_risk(
    payload: RiskPauseRequest,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    guard = _guard(container)
    changes = [PauseChange(scope=c.scope, paused=c.paused) for c in payload.changes]
    seen: set[str] = set()
    for change in changes:
        if change.scope in seen:
            raise HTTPException(status_code=400, detail=f"重复的暂停阶段: {change.scope}")
        seen.add(change.scope)

    reason = (payload.reason or "").strip()
    if any(change.paused for change in changes) and not reason:
        raise HTTPException(status_code=400, detail="暂停必须填写原因")
    if any(not change.paused for change in changes) and not payload.confirm:
        return {
            "status": "confirmation_required",
            "requires_confirmation": True,
            "message": "恢复全局运行需要二次确认；请确认后再次提交。",
            "changes": [{"scope": c.scope, "paused": c.paused} for c in changes],
            "risk": guard.status(),
            "audit_entries": 0,
        }

    # updated_by 不信任前端字段：请求可能来自多账号，但全局暂停是整机状态，
    # 记录为 manual 即可；未来接入操作员身份时从认证态读取。
    by = str(getattr(request.state, "user_id", "") or "manual")
    try:
        result = guard.apply(changes, reason, by=by)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "status": "applied",
        "requires_confirmation": False,
        "message": "全局暂停状态已更新。",
        "changes": result["changes"],
        "risk": result["status"],
        "audit_entries": result["audit_entries"],
    }
