"""T06777 FR-05 真实 HTTP 冒烟：独立挂载 api_risk，uvicorn 127.0.0.1:18080。

为什么单独挂路由：不触碰本机生产 DB，也不启动浏览器/调度器；只验证
GET status / POST pause / 恢复二次确认 在真实 HTTP 上的契约。
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.risk_guard import RiskGuard
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.routes import api_risk

BASE = "http://127.0.0.1:18080"


def request(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    data = None
    headers = {"Content-Type": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def main() -> None:
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    repo = Repository(str(Path(tmp.name) / "risk-http.db"))

    class _C:
        risk_guard = RiskGuard(repo=repo)
        event_bus = None

    container = _C()
    app = FastAPI()
    app.include_router(api_risk.router)
    app.dependency_overrides[get_container] = lambda: container

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=18080, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        try:
            code, _ = request("GET", "/api/v3/risk/status")
            if code == 200:
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.1)

    evidence: list[dict] = []

    code, body = request("GET", "/api/v3/risk/status")
    evidence.append({"step": "status_initial", "code": code, "body": body})
    assert code == 200
    assert body["risk"]["any_paused"] is False

    code, body = request(
        "POST",
        "/api/v3/risk/pause",
        {"changes": [{"scope": "collect", "paused": True}], "reason": ""},
    )
    evidence.append({"step": "pause_without_reason", "code": code, "body": body})
    assert code == 400
    assert "原因" in body["detail"]

    code, body = request(
        "POST",
        "/api/v3/risk/pause",
        {
            "changes": [
                {"scope": "collect", "paused": True},
                {"scope": "execute", "paused": True},
            ],
            "reason": "HTTP 冒烟：平台风控告警",
        },
    )
    evidence.append({"step": "pause_collect_execute", "code": code, "body": body})
    assert code == 200 and body["status"] == "applied"
    assert set(body["risk"]["paused_scopes"]) == {"collect", "execute"}
    assert body["risk"]["scopes"][0]["updated_at"].endswith("+00:00")

    code, body = request("GET", "/api/v3/risk/status")
    evidence.append({"step": "status_after_pause", "code": code, "body": body})
    assert code == 200
    assert body["risk"]["summary"] == "全局已暂停：采集、执行"

    code, body = request(
        "POST",
        "/api/v3/risk/pause",
        {"changes": [{"scope": "collect", "paused": False}], "reason": "恢复采集"},
    )
    evidence.append({"step": "resume_without_confirm", "code": code, "body": body})
    assert code == 200 and body["status"] == "confirmation_required"
    assert "collect" in body["risk"]["paused_scopes"]

    code, body = request(
        "POST",
        "/api/v3/risk/pause",
        {"changes": [{"scope": "collect", "paused": False}], "reason": "恢复采集", "confirm": True},
    )
    evidence.append({"step": "resume_collect_confirm", "code": code, "body": body})
    assert code == 200 and body["status"] == "applied"
    assert body["risk"]["paused_scopes"] == ["execute"]

    code, body = request(
        "POST",
        "/api/v3/risk/pause",
        {"changes": [{"scope": "execute", "paused": False}], "reason": "", "confirm": True},
    )
    evidence.append({"step": "resume_execute_confirm", "code": code, "body": body})
    assert code == 200 and body["status"] == "applied"
    assert body["risk"]["any_paused"] is False

    out = Path(__file__).with_name("t06777-http-smoke.json")
    out.write_text(
        json.dumps({"ok": True, "steps": evidence, "db": str(Path(tmp.name) / "risk-http.db")},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"HTTP_SMOKE_OK steps={len(evidence)} evidence={out}")
    server.should_exit = True
    thread.join(timeout=5)
    repo.engine.dispose()


if __name__ == "__main__":
    main()
