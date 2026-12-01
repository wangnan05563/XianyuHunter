"""FR-17 熔断控制台 API

端点：
- GET  /api/v3/circuit/status  五类熔断源当前状态（WAF/验证码/异常登录/任务阈值/全局暂停）+ 降速期
- POST /api/v3/circuit/release 手动解除：必须填原因；未 confirm 返回 confirmation_required
- GET  /api/v3/circuit/history 最近审计（circuit_console.release 事件）

为什么与 /api/v3/risk 分开：
- risk 只承载"人为触发的三通道暂停"（apply/resume）；
- circuit 是**多源聚合视图**（含 WAF、验证码、账号异常、批次失败），
  解除时按源分派动作（waf.reset / batch 清零 / 仅落审计），不是同一件事。
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from xianyu_hunter.container import Container
from xianyu_hunter.modules import circuit_console
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/v3/circuit", tags=["circuit"])


class CircuitReleaseRequest(BaseModel):
    source: Literal[
        "consecutive_failures", "captcha_block",
        "abnormal_login", "task_failure_threshold", "global_pause",
    ]
    reason: str = Field(default="", max_length=200)
    confirm: bool = False


def _resolve_waf(container: Container):
    """从 orchestrator 单例惰性拿 WAFGuard；未启动则 None，快照里显示"未接入"。"""
    try:
        from xianyu_hunter.modules.login_orchestrator import get_orchestrator
        orch = get_orchestrator()
        anti = getattr(orch, "anti", None) or getattr(orch, "_anti", None)
        waf = getattr(anti, "waf", None) if anti is not None else None
        if waf is not None:
            return waf
    except Exception:  # noqa: BLE001
        pass
    # 备选：全局单例（若之前有装配）
    return getattr(container, "waf_guard", None)


def _resolve_risk_guard(container: Container):
    guard = getattr(container, "risk_guard", None)
    if guard is None:
        from xianyu_hunter.modules.risk_guard import RiskGuard
        guard = RiskGuard(
            repo=container.repo,
            event_bus=getattr(container, "event_bus", None),
        )
        setattr(container, "risk_guard", guard)
    return guard


@router.get("/status")
def get_circuit_status(container: Container = Depends(get_container)) -> dict[str, Any]:
    snapshot = circuit_console.collect_snapshot(
        container.repo,
        waf_guard=_resolve_waf(container),
        risk_guard=_resolve_risk_guard(container),
    )
    return {"status": "ok", "circuit": snapshot}


@router.post("/release")
def release_circuit(
    payload: CircuitReleaseRequest,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    by = str(getattr(request.state, "user_id", "") or "manual")
    try:
        result = circuit_console.release(
            container.repo,
            payload.source,
            payload.reason,
            confirm=payload.confirm,
            by=by,
            waf_guard=_resolve_waf(container),
            risk_guard=_resolve_risk_guard(container),
        )
    except circuit_console.ReleaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result


@router.get("/history")
def get_circuit_history(
    container: Container = Depends(get_container),
    limit: int = 30,
) -> dict[str, Any]:
    items = circuit_console.history(container.repo, limit=limit)
    return {"items": items, "count": len(items)}
