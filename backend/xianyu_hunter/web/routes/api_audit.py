"""行动中心审计回放 API（FR-23）

端点：
- GET /api/v3/audit/{trace_id}  按动作回执里的 trace_id 回放一次动作：动作、结果、
  确认等级、失败原因与脱敏后的 payload/result。

审计回放只返回当前用户的记录；token/cookie/secret 等敏感键在服务层已脱敏。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from xianyu_hunter.container import Container
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.services.action_cards import ActionCardService
from xianyu_hunter.web.utils import owner_user_id

router = APIRouter(prefix="/api/v3/audit", tags=["action-audit"])


@router.get("/{trace_id}")
def get_audit(
    trace_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    audit = ActionCardService(container).get_audit(owner_user_id(request), trace_id)
    if audit is None:
        raise HTTPException(status_code=404, detail="审计记录不存在")
    return audit
