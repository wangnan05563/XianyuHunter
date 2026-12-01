# -*- coding: utf-8 -*-
"""T06806 可访问性审查专用：零副作用 SPA 静态服务 + API stub。

⚠ 不得导入 xianyu_hunter 任何模块：全生命周期实例会读取真实数据目录、
启动任务调度器并可能触发真实采集/通知副作用（2026-12-01 实测确认）。
本服务只挂 release/spa 静态产物 + 最小 GET API stub（空数据），
足以渲染页面骨架/组件/表单供响应式、对比度、axe、键盘审查。

用法: python scripts/a11y/serve_stub_t06806.py [port=8020]
"""
import mimetypes
import sys
from pathlib import Path

# Windows 注册表可能把 .js 映射为 text/plain → FileResponse 给出错误 MIME，
# 浏览器拒绝执行 module script，SPA 永远停在 loading splash（2026-12-01 实测）
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/manifest+json", ".webmanifest")

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8020
REPO = Path(__file__).resolve().parents[2]
SPA_DIR = REPO / "release" / "spa"

from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

app = FastAPI()

# ---- API stub（页面骨架渲染所需，全部只读空数据）----
EMPTY_LIST = {"items": [], "total": 0, "page": 1, "size": 20, "pages": 1}

_stub = {
    "/healthz": {"status": "stub"},
    # InboxListResponse（frontend/src/api/inbox.ts:60-89）——MainLayout 徽章依赖 counts
    "/api/inbox": {
        "items": [], "groups": [], "total": 0, "limit": 20, "offset": 0,
        "counts": {"total": 0, "unread": 0, "by_type": {}, "by_priority": {}},
        "filters": {"types": [], "read": None, "priority": None},
        "summary": {"pending": 0, "processed_today": 0,
                    "avg_response_minutes": None, "weekly_rate": 0},
        "types": [], "priorities": [], "generated_at": "2026-12-01T00:00:00Z",
    },
    # TodayAlert（frontend/src/api/stats.ts + useNotificationModel）：MainLayout 依赖 alerts.counts
    "/api/stats/today": {"alerts": {"counts": {"failed": 0, "timeout": 0, "low_eval": 0},
                                    "failed_orders": [], "timeout_pending": [],
                                    "low_evaluations": []}},
    "/api/stats": {"today": {"new_items": 0, "opportunities": 0, "orders": 0},
                   "overview": {"tasks": 0, "running": 0, "items": 0, "orders": 0}},
    "/api/stats/trend": {"metric": "items", "range_hours": 24, "series": [],
                         "summary": {"min": 0, "max": 0, "avg": 0, "current": 0}},
    # Dashboard 其余契约（frontend/src/api/types.ts:667-780, price.ts:37）
    "/api/stats/business-kpi": {"kpis": [], "range_days": 7, "generated_at": "2026-12-01T00:00:00Z"},
    "/api/events/recent": {"events": []},
    "/api/stats/eval-funnel": {"range_days": 7, "generated_at": "2026-12-01T00:00:00Z",
                               "stages": [], "metrics": {"hit_rate": 0, "false_positive_rate": 0,
                                                          "conversion_rate": 0, "overall_rate": 0}},
    "/api/stats/price-trend": {"task_id": None, "generated_at": "2026-12-01T00:00:00Z",
                               "today_avg": 0, "d7_avg": 0, "d30_avg": 0,
                               "delta_pct_7d": 0, "delta_pct_30d": 0, "series": []},
    "/api/prices/histogram": {"bins": [], "summary": {
        "count": 0, "min": 0, "max": 0, "mean": 0, "median": 0, "p25": 0, "p75": 0,
        "compare": {"yesterday": 0, "last7d": 0, "last30d": 0, "diff_pct": 0},
        "task_price_range": {"min_price": None, "max_price": None}},
        "scope": {"mode": "all", "task_id": None, "label": "全部"}, "mode": "all"},
    "/api/tasks": EMPTY_LIST,
    "/api/items": EMPTY_LIST,
    "/api/orders": EMPTY_LIST,
    "/api/evaluations": EMPTY_LIST,
    "/api/notifications": {"items": [], "unread": 0, "total": 0},
    "/api/logs": EMPTY_LIST,
    "/api/logs/errors": EMPTY_LIST,
    "/api/config": {},
    "/api/search-config": {},
    "/api/eval-config": {},
    "/api/notifier/config": {"channels": []},
    "/api/ai/config": {"providers": []},
    "/api/chatbot/config": {"enabled": False},
    "/api/accounts": {"accounts": []},
    "/api/proxies": [],
    "/api/db-admin/tables": {"tables": []},
    "/api/tunnel/status": {"running": False, "provider": "none"},
    "/api/auth/me": {"logged_in": True, "user_id": "default"},
    "/api/v3/price-intelligence/bp1": {"baseline": None, "series": []},
    "/api/v3/proposals": {"items": []},
    "/api/v3/pairing/devices": {"devices": []},
}


# ⚠ 前端构建 base='/xianyu/'（vite.config.ts:103），资源与 API 均带 /xianyu 前缀，
#    必须按域名模式挂载，否则 JS 404 页面空白、审查全部失真（2026-12-01 实测）。
@app.get("/xianyu/api/events/stream")
async def _sse():
    return JSONResponse({"detail": "stub"}, status_code=200)


@app.api_route("/xianyu/api/{rest:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def _api_stub(rest: str, request: Request):
    path = "/api/" + rest
    if path in _stub:
        return _stub[path]
    if request.method != "GET":
        return {"ok": True}
    return {"items": [], "total": 0}


@app.get("/xianyu/")
async def _spa_root():
    return FileResponse(SPA_DIR / "index.html")


@app.get("/xianyu/{rest:path}")
async def _spa(rest: str):
    f = (SPA_DIR / rest).resolve()
    if f.is_file() and f.is_relative_to(SPA_DIR.resolve()):
        return FileResponse(f)
    return FileResponse(SPA_DIR / "index.html")  # SPA fallback（BrowserRouter 深链）


@app.get("/")
async def _redirect():
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/xianyu/")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")
