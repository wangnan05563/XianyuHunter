"""FR-28 AI 副驾（只读）REST 入口

- POST /api/v3/copilot/ask    自然语言只读问答（带 sources / degraded）
- GET  /api/v3/copilot/tools  只读工具白名单
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from loguru import logger
from pydantic import BaseModel, Field

from xianyu_hunter.modules.copilot import ReadOnlyCopilot

router = APIRouter(prefix="/api/v3/copilot", tags=["copilot"])


def _resolve_copilot(request: Request) -> ReadOnlyCopilot:
    container = getattr(request.app.state, "container", None)
    if container is None:
        raise HTTPException(status_code=503, detail="container 未初始化")
    copilot = getattr(container, "copilot", None)
    if copilot is None:
        try:
            copilot = ReadOnlyCopilot(container.engine)  # type: ignore[attr-defined]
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
    result = copilot.ask(body.question, top_n=body.top_n)
    logger.debug(f"[FR-28] copilot ask degraded={result['degraded']} tools={result['tools_used']}")
    return result


@router.get("/tools")
def tools(request: Request) -> dict[str, Any]:
    return {"tools": _resolve_copilot(request).list_tools(), "readonly": True}
