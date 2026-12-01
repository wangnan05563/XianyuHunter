"""FR-30 AI 提案与确认 REST 入口（T06798）

- POST /api/v3/proposals/generate   AI/前端生成提案（只登记，不写任何配置）
- GET  /api/v3/proposals            提案列表（可按状态过滤）
- GET  /api/v3/proposals/{id}       提案详情（diff/impact/undo，不含令牌）
- POST /api/v3/proposals/{id}/confirm  凭一次性令牌确认执行（进审计）
- POST /api/v3/proposals/{id}/reject   否决提案
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request

from xianyu_hunter.container import Container
from xianyu_hunter.modules.proposal import (
    KINDS,
    ProposalEngine,
    ProposalError,
)
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/v3/proposals", tags=["proposals"])


def _resolve_engine(request: Request, container: Container) -> ProposalEngine:
    engine = getattr(container, "_proposal_engine", None)
    if engine is None:
        # 测试/定制场景可在容器上预注入 proposal_engine（指向隔离配置路径）
        engine = getattr(container, "proposal_engine", None)
        if engine is None:
            from xianyu_hunter.web.routes.api_config import CONFIG_FILE
            engine = ProposalEngine(container.repo, CONFIG_FILE)
        container._proposal_engine = engine
    return engine


@router.post("/generate")
def generate_proposal(
    request: Request,
    payload: dict[str, Any] = Body(...),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    kind = payload.get("kind")
    if kind not in KINDS:
        raise HTTPException(status_code=400,
                            detail=f"不支持的提案类型：{kind}（可选：{'/'.join(KINDS)}）")
    user_id = getattr(request.state, "user_id", None) or "default"
    try:
        return _resolve_engine(request, container).generate(
            user_id, kind, payload.get("payload") or {},
            source=str(payload.get("source") or "ai"),
        )
    except ProposalError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))


@router.get("")
def list_proposals(
    request: Request,
    container: Container = Depends(get_container),
    status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    user_id = getattr(request.state, "user_id", None) or "default"
    items = _resolve_engine(request, container).list(user_id, status=status, limit=limit)
    return {"items": items, "total": len(items)}


@router.get("/{proposal_id}")
def get_proposal(
    proposal_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    user_id = getattr(request.state, "user_id", None) or "default"
    try:
        return _resolve_engine(request, container).get(user_id, proposal_id)
    except ProposalError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))


@router.post("/{proposal_id}/confirm")
def confirm_proposal(
    proposal_id: str,
    request: Request,
    payload: dict[str, Any] = Body(...),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    user_id = getattr(request.state, "user_id", None) or "default"
    token = str(payload.get("token") or "")
    try:
        return _resolve_engine(request, container).confirm(user_id, proposal_id, token)
    except ProposalError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))


@router.post("/{proposal_id}/reject")
def reject_proposal(
    proposal_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    user_id = getattr(request.state, "user_id", None) or "default"
    try:
        return _resolve_engine(request, container).reject(user_id, proposal_id)
    except ProposalError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
