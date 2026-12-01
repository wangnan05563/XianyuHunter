"""FR-16 统一诊断与自愈 API（T06793）。

- GET  /api/diagnostics/profiles  当前账号多档案 freshness（纯只读，不落审计）
- POST /api/diagnostics/run       诊断（heal=true 时按低成本→高成本执行自愈），全程审计
- GET  /api/diagnostics/history   诊断/自愈审计历史（events type=diagnostics.run）

安全口径：诊断对象默认当前活跃账号；指定其他 user_id 仅对 default
（单用户/管理令牌）放开，与 api_accounts 的越权修复口径一致。
自愈原语惰性接线 login_orchestrator，不改变其生产口径；不静默重试。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from xianyu_hunter.infra.repository_base import get_repository
from xianyu_hunter.modules import diagnostics as diag

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/diagnostics", tags=["diagnostics"])

_DEFAULT_USER = "default"


def _resolve_target_user(request: Request, requested: str | None) -> str:
    state_uid = getattr(request.state, "user_id", _DEFAULT_USER) or _DEFAULT_USER
    target = requested or state_uid
    if state_uid != _DEFAULT_USER and target != state_uid:
        raise HTTPException(status_code=403, detail="只能对当前登录账号执行诊断")
    return target


def _layers_provider():
    """浏览器 Cookie 层状态（服务未启动采集会话时返回 None → layers_unknown）"""
    def provide():
        from xianyu_hunter.modules.login_orchestrator import get_orchestrator
        states = get_orchestrator().cookie_rotator.get_all_states()
        if isinstance(states, dict):
            return [{"name": k, **(v if isinstance(v, dict) else {"valid": bool(v)})}
                    for k, v in states.items()]
        return list(states or [])
    return provide


class RunBody(BaseModel):
    user_id: str | None = Field(None, description="目标账号，缺省为当前登录账号")
    heal: bool = Field(False, description="true 时对可自愈问题执行一次自愈步骤")


@router.get("/profiles")
def get_profiles(request: Request, user_id: str | None = None) -> dict[str, Any]:
    target = _resolve_target_user(request, user_id)
    repo = get_repository()
    profiles = diag.collect_profiles(repo, target, layers_provider=_layers_provider())
    issues = diag.diagnose(profiles)
    return {
        "user_id": target,
        "profiles": {k: v for k, v in profiles.items() if k != "cookies_source"},
        "issues": issues,
        "summary": {
            "issue_count": len(issues),
            "critical": sum(1 for i in issues if i["severity"] == "critical"),
            "self_healable": sum(1 for i in issues if i["self_healable"]),
        },
    }


@router.post("/run")
def run(body: RunBody, request: Request) -> dict[str, Any]:
    target = _resolve_target_user(request, body.user_id)
    repo = get_repository()
    try:
        return diag.run_diagnostics(
            repo, target, heal=body.heal, layers_provider=_layers_provider())
    except Exception as exc:  # noqa: BLE001 - 编排异常也要给可读原因
        logger.exception("统一诊断执行失败")
        raise HTTPException(status_code=500, detail=f"诊断执行失败：{exc}") from exc


@router.get("/history")
def history(request: Request, user_id: str | None = None,
            limit: int = 10) -> dict[str, Any]:
    target = _resolve_target_user(request, user_id)
    repo = get_repository()
    return {"runs": diag.list_audit_runs(repo, target, limit=min(max(limit, 1), 50))}
