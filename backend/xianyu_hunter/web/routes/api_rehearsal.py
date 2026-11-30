"""FR-11 演练 2.0：五步报告与诊断包的读取端点。

报告由任务级（POST /api/tasks/{id}/dry-run）与商品级
（POST /api/opportunities/{item_id}/rehearsal）演练编排层写入 events 表，
本路由只读：列表 / 单份报告 / 诊断包（zip：report.json + report.md + 脱敏截图）。
"""
from __future__ import annotations

import io
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from xianyu_hunter.container import Container
from xianyu_hunter.modules import rehearsal
from xianyu_hunter.web.deps import get_container

router = APIRouter(prefix="/api/rehearsal", tags=["rehearsal"])


def _resolve_user_id(request: Request) -> str:
    return getattr(request.state, "user_id", "default") or "default"


@router.get("")
def list_rehearsal_reports(
    request: Request,
    limit: int = Query(20, ge=1, le=100),
    task_id: str | None = Query(None),
    item_id: str | None = Query(None),
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """最近的演练 2.0 报告列表（可按任务/商品过滤）。"""
    _resolve_user_id(request)
    reports = rehearsal.list_reports(container.repo, limit=limit, task_id=task_id)
    if item_id:
        reports = [r for r in reports if r.get("item_id") == item_id]
    return {
        "reports": reports[:limit],
        "total": len(reports),
        "generated_at": rehearsal.now_iso(),
    }


def _require_report(container: Container, report_id: str) -> dict[str, Any]:
    report = rehearsal.load_report(container.repo, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="演练报告不存在或已被清理")
    return report


@router.get("/{report_id}")
def get_rehearsal_report(
    report_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> dict[str, Any]:
    """单份五步报告（含每步状态、耗时、失败原因与脱敏截图文件名）。"""
    _resolve_user_id(request)
    return _require_report(container, report_id)


@router.get("/{report_id}/bundle")
def download_rehearsal_bundle(
    report_id: str,
    request: Request,
    container: Container = Depends(get_container),
) -> StreamingResponse:
    """导出诊断包 zip：report.json + report.md + screenshots/（均已脱敏）。"""
    _resolve_user_id(request)
    report = _require_report(container, report_id)
    bundle = rehearsal.build_bundle(report)
    filename = f"rehearsal-{report_id[:12]}.zip"
    return StreamingResponse(
        io.BytesIO(bundle),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
