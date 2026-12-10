"""FR-28 AI 副驾（只读）REST 入口

- POST /api/v3/copilot/ask    自然语言只读问答（带 sources / degraded）
- GET  /api/v3/copilot/tools  只读工具白名单
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, Field

from xianyu_hunter.modules.copilot import ProposalCopilot, ReadOnlyCopilot

router = APIRouter(prefix="/api/v3/copilot", tags=["copilot"])


def _resolve_proposal_engine(container: Any):
    """复用 api_proposals 的容器级 ProposalEngine 缓存，避免两个入口各自建引擎。"""
    engine = getattr(container, "_proposal_engine", None)
    if engine is not None:
        return engine
    engine = getattr(container, "proposal_engine", None)
    if engine is not None:
        container._proposal_engine = engine
        return engine
    repo = getattr(container, "repo", None)
    if repo is None:
        return None
    from xianyu_hunter.modules.proposal import ProposalEngine
    from xianyu_hunter.web.routes.api_config import CONFIG_FILE

    engine = ProposalEngine(repo, CONFIG_FILE)
    container._proposal_engine = engine
    return engine


def _resolve_copilot(request: Request) -> ProposalCopilot:
    container = getattr(request.app.state, "container", None)
    if container is None:
        raise HTTPException(status_code=503, detail="container 未初始化")
    copilot = getattr(container, "copilot", None)
    if isinstance(copilot, ProposalCopilot):
        return copilot
    try:
        engine = getattr(container, "engine", None) or container.repo.engine  # type: ignore[attr-defined]
        readonly = copilot if isinstance(copilot, ReadOnlyCopilot) else ReadOnlyCopilot(engine)
        copilot = ProposalCopilot(readonly, _resolve_proposal_engine(container))
        container.copilot = copilot  # type: ignore[attr-defined]
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"copilot 未就绪: {e}") from e
    return copilot


class AskReq(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    top_n: int = Field(default=5, ge=1, le=20)


@router.post("/ask")
def ask(request: Request, body: AskReq) -> dict[str, Any]:
    copilot = _resolve_copilot(request)
    user_id = getattr(request.state, "user_id", None) or "default"
    result = copilot.ask(body.question, top_n=body.top_n, user_id=user_id)
    logger.debug(f"[FR-28/30] copilot ask intent={result.get('intent')} "
                 f"degraded={result['degraded']} tools={result['tools_used']}")
    return result


@router.get("/tools")
def tools(request: Request) -> dict[str, Any]:
    copilot = _resolve_copilot(request)
    return {
        "tools": copilot.list_tools(),
        "proposal_tools": copilot.list_proposal_tools(),
        "readonly": True,
        "proposal_enabled": copilot.proposal_engine is not None,
    }
