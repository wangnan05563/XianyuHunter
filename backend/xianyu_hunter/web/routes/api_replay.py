"""FR-13 执行回放端点（T06791）。

回放构建走 modules/replay（trace_id 串链、摘要防篡改、证据脱敏）；
本路由只做参数校验、用户隔离与响应组装：
- POST /api/replay/build   按 task（可选 trace/run）构建并落库
- GET  /api/replay/latest   任务最近一轮的回放（行动中心/订单页入口用）
- GET  /api/replay/{trace_id}            读取回放 + digest 重算校验（intact）
- GET  /api/replay/{trace_id}/bundle     导出脱敏诊断包 zip
"""
from __future__ import annotations

import io
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from xianyu_hunter.container import Container
from xianyu_hunter.modules import replay
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/replay", tags=["replay"])


def _resolve_user_id(request: Request) -> str | None:
    return getattr(request.state, "user_id", None) or "default"


_ERR_TASK_NOT_FOUND = '任务不存在'
_ERR_REPLAY_NOT_FOUND = '该链路暂无已落库回放'


@router.post("/build")
def build_replay(
    payload: dict[str, Any],
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """构建一轮执行回放并落库（同一 trace 重复构建幂等覆盖为最新事件行）"""
    user_id = _resolve_user_id(request)
    task_id = str(payload.get("task_id") or "").strip()
    if not task_id:
        raise HTTPException(status_code=400, detail="缺少 task_id")
    built = replay.build_replay(
        container.repo,
        task_id=task_id,
        trace_id=payload.get("trace_id"),
        run_id=payload.get("run_id"),
        user_id=user_id,
    )
    if built is None:
        raise HTTPException(status_code=404, detail=_ERR_TASK_NOT_FOUND)
    replay.save_replay(container.repo, built)
    return {"replay": built, "intact": True}


@router.get("/latest")
def latest_replay(
    request: Request,
    task_id: str = Query(...),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """任务入口：优先返回已落库的最新回放，没有则按当前快照 run_id 现场构建（不落库）"""
    user_id = _resolve_user_id(request)
    if user_id is not None:
        task = container.repo.get_task(task_id, user_id)
    else:
        task = container.repo.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=_ERR_TASK_NOT_FOUND)

    import json as _json
    state = task.get("execution_state")
    # repo.get_task 对 JSON 列可能已解析成 dict，也可能是原始字符串（与 build_replay 同口径）
    snapshot = state if isinstance(state, dict) else None
    if isinstance(state, str) and state:
        try:
            snapshot = _json.loads(state)
        except ValueError:
            snapshot = None
    trace = (snapshot or {}).get("run_id")
    stored = replay.load_replay_by_trace(container.repo, trace, user_id=user_id) if trace else None
    if stored is not None:
        return {"replay": stored, "intact": replay.verify_digest(stored), "source": "stored"}
    built = replay.build_replay(
        container.repo, task_id=task_id, user_id=user_id
    )
    if built is None:
        raise HTTPException(status_code=404, detail=_ERR_TASK_NOT_FOUND)
    return {"replay": built, "intact": replay.verify_digest(built), "source": "built"}


@router.get("/history/{task_id}")
def replay_history(
    request: Request,
    task_id: str,
    limit: int = Query(10, ge=1, le=50),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """任务回放历史（含每条 intact 校验结果）"""
    user_id = _resolve_user_id(request)
    return {"replays": replay.list_replays(container.repo, task_id, limit=limit, user_id=user_id)}


@router.get("/{trace_id}")
def get_replay(
    trace_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """按链路号读取回放；digest 重算不符时 intact=false（防篡改证据）"""
    user_id = _resolve_user_id(request)
    stored = replay.load_replay_by_trace(container.repo, trace_id, user_id=user_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=_ERR_REPLAY_NOT_FOUND)
    return {"replay": stored, "intact": replay.verify_digest(stored)}


@router.get("/{trace_id}/bundle/preview")
def preview_replay_bundle(
    trace_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """FR-31 导出前预览：返回脱敏后文件清单/大小/SHA256 与聊天正文剔除统计，不含正文"""
    user_id = _resolve_user_id(request)
    stored = replay.load_replay_by_trace(container.repo, trace_id, user_id=user_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=_ERR_REPLAY_NOT_FOUND)
    if not replay.verify_digest(stored):
        raise HTTPException(status_code=409, detail="回放摘要校验失败，内容疑似被篡改，禁止导出")
    return replay.bundle_preview(stored)


@router.get("/{trace_id}/bundle")
def download_replay_bundle(
    trace_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> StreamingResponse:
    """导出脱敏诊断包 zip（replay.json + replay.md + manifest.json 摘要）"""
    user_id = _resolve_user_id(request)
    stored = replay.load_replay_by_trace(container.repo, trace_id, user_id=user_id)
    if stored is None:
        raise HTTPException(status_code=404, detail=_ERR_REPLAY_NOT_FOUND)
    if not replay.verify_digest(stored):
        raise HTTPException(status_code=409, detail="回放摘要校验失败，内容疑似被篡改，禁止导出")
    bundle = replay.build_bundle(stored)
    filename = f"replay-{trace_id[:12]}.zip"
    return StreamingResponse(
        io.BytesIO(bundle),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
