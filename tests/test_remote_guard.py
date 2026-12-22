"""T06892：远程门控、限流与日志脱敏单元测试。"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from starlette.requests import Request

from xianyu_hunter.web.middleware.remote_guard import (
    RemoteGuardMiddleware,
    _forwarded_ip,
    _is_remote_request,
    redact_sensitive,
)


def _app(enabled: bool, limit: int = 2) -> FastAPI:
    app = FastAPI()

    @app.get("/api/protected")
    def protected():
        return {"ok": True}

    @app.get("/api/tunnel/status")
    def tunnel_status():
        return {"ok": True}

    app.add_middleware(RemoteGuardMiddleware, enabled=enabled, limit_per_minute=limit)
    return app


def test_remote_request_blocked_when_gate_disabled() -> None:
    client = TestClient(_app(False), raise_server_exceptions=False)
    resp = client.get("/api/protected", headers={"x-forwarded-for": "203.0.113.9"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "REMOTE_ACCESS_DISABLED"

    # 隧道引导入口必须放行，否则用户无法自助开启
    assert client.get(
        "/api/tunnel/status", headers={"x-forwarded-for": "203.0.113.9"}
    ).status_code == 200


def test_local_request_is_not_gated() -> None:
    client = TestClient(_app(False), raise_server_exceptions=False)
    assert client.get("/api/protected").status_code == 200


def test_all_proxy_headers_are_recognized_as_remote() -> None:
    client = TestClient(_app(False), raise_server_exceptions=False)
    for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
        resp = client.get("/api/protected", headers={header: "203.0.113.11"})
        assert resp.status_code == 403
        assert resp.json()["code"] == "REMOTE_ACCESS_DISABLED"


def test_healthz_is_exempt_even_when_gate_disabled() -> None:
    client = TestClient(_app(False), raise_server_exceptions=False)
    # /healthz 不在测试 app 中，但豁免判定按路径前缀，先验中间件不拦截
    assert client.get("/healthz", headers={"x-forwarded-for": "203.0.113.12"}).status_code == 404


def test_remote_rate_limit_returns_retry_after() -> None:
    client = TestClient(_app(True, limit=2), raise_server_exceptions=False)
    headers = {"x-forwarded-for": "203.0.113.10"}
    assert client.get("/api/protected", headers=headers).status_code == 200
    assert client.get("/api/protected", headers=headers).status_code == 200
    third = client.get("/api/protected", headers=headers)
    assert third.status_code == 429
    assert int(third.headers["Retry-After"]) >= 1


def test_dynamic_enabled_callable_is_read_per_request() -> None:
    """隧道启停热更新开关后无需重建中间件/重启服务，下一次请求立即生效。"""
    state = {"enabled": False}
    app = FastAPI()

    @app.get("/api/protected")
    def protected():
        return {"ok": True}

    app.add_middleware(
        RemoteGuardMiddleware,
        enabled=lambda: state["enabled"],
        limit_per_minute=10,
    )
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"x-forwarded-for": "203.0.113.20"}
    assert client.get("/api/protected", headers=headers).status_code == 403

    state["enabled"] = True
    assert client.get("/api/protected", headers=headers).status_code == 200


def test_enabled_getter_failure_fails_closed() -> None:
    """开关读取异常必须按关闭处理，不能误放开远程访问。"""
    app = FastAPI()

    @app.get("/api/protected")
    def protected():
        return {"ok": True}

    def _boom() -> bool:
        raise RuntimeError("settings unavailable")

    app.add_middleware(
        RemoteGuardMiddleware,
        enabled=_boom,
        limit_per_minute=10,
    )
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/api/protected", headers={"x-forwarded-for": "203.0.113.21"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "REMOTE_ACCESS_DISABLED"


def test_xianyu_prefixed_exempt_path_is_normalized() -> None:
    """/xianyu 命名空间下的引导端点也必须命中豁免，否则远程无法自助开启。"""
    app = FastAPI()

    @app.get("/xianyu/api/tunnel/status")
    def prefixed_status():
        return {"ok": True}

    app.add_middleware(
        RemoteGuardMiddleware,
        enabled=False,
        limit_per_minute=10,
    )
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get(
        "/xianyu/api/tunnel/status",
        headers={"x-forwarded-for": "203.0.113.22"},
    )
    assert resp.status_code == 200


def test_redact_sensitive_keeps_key_and_masks_value() -> None:
    text = (
        "Authorization: Bearer sk-live-123456 "
        "token=abc123 password: p@ss Cookie=xh_token=secret; "
        "https://x.test/api?api_key=k&x=1"
    )
    redacted = redact_sensitive(text)
    assert "sk-live-123456" not in redacted
    assert "abc123" not in redacted
    assert "p@ss" not in redacted
    assert "secret" not in redacted
    assert "k&" not in redacted
    assert "Authorization: ***" in redacted
    assert "token=***" in redacted
    assert "api_key=***" in redacted


def test_cookie_header_masks_all_pairs_but_keeps_url() -> None:
    text = "Cookie: a=1; xh_token=secret; b=2 https://x.test/api?token=abc"
    redacted = redact_sensitive(text)
    assert "secret" not in redacted
    assert "abc" not in redacted
    assert "Cookie: ***" in redacted



def test_direct_remote_peer_ignores_spoofed_forwarded_header() -> None:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/protected",
        "headers": [(b"x-forwarded-for", b"10.0.0.1")],
        "client": ("203.0.113.13", 4321),
    }
    request = Request(scope)
    assert _forwarded_ip(request) == "203.0.113.13"
    assert _is_remote_request(request) is True
