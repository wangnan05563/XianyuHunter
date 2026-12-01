"""FR-33 桌面/移动端设备配对（T06801）后端测试

最小 FastAPI + 认证中间件 + pairing router（绕开主 app 全生命周期，
避免 TestClient 触发内网穿透隧道自动启动）。
"""
from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from sqlalchemy import create_engine, text
from starlette.testclient import TestClient

from xianyu_hunter.infra.db_models import Base
from xianyu_hunter.web.services.pairing import (
    PairingService,
    is_private_host,
    normalize_code,
    set_pairing_service,
)

_CODE_RE = re.compile(r"^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$")


class _NoSessionManager:
    """stub：让中间件 session 路径恒失败，落到配对设备路径"""

    def verify_session(self, token):
        return None


@pytest.fixture()
def client(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'pairing.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    svc = PairingService(engine)
    set_pairing_service(svc)

    monkeypatch.setattr("xianyu_hunter.config.get_settings",
                        lambda: SimpleNamespace(web_token="wt-admin"))
    monkeypatch.setattr("xianyu_hunter.web.services.user_manager.get_user_manager",
                        lambda: _NoSessionManager())

    app = FastAPI()
    from xianyu_hunter.web.middleware.auth import setup_auth_middleware
    from xianyu_hunter.web.routes.api_pairing import router
    setup_auth_middleware(app)
    app.include_router(router)

    @app.get("/api/ping")
    def ping(request: Request):
        return {"user": getattr(request.state, "user_id", None),
                "device": getattr(request.state, "paired_device", None)}

    yield TestClient(app, raise_server_exceptions=False), svc, engine
    set_pairing_service(None)


ADMIN = {"Authorization": "Bearer wt-admin"}


def _new_code(client) -> str:
    res = client[0].post("/api/v3/pairing/code", headers=ADMIN)
    assert res.status_code == 200, res.text
    body = res.json()
    assert _CODE_RE.match(body["code"])
    assert body["expires_in"] == 300
    return body["code"]


def test_code_format_single_use(client):
    c, _, _ = client
    code = _new_code(client)
    res = c.post("/api/v3/pairing/consume", json={
        "code": code, "device_name": "Pixel", "platform": "mobile-web"})
    assert res.status_code == 200, res.text
    assert res.json()["token"]
    # 一次性：同一码第二次兑换必须 410
    res2 = c.post("/api/v3/pairing/consume", json={
        "code": code, "device_name": "Another", "platform": "mobile-web"})
    assert res2.status_code == 410


def test_code_short_lived(client):
    c, _, engine = client
    code = _new_code(client)
    with engine.connect() as conn:
        conn.execute(text(
            "UPDATE pairing_codes SET expires_at=:e"),
            {"e": "2020-01-01T00:00:00+00:00"})
        conn.commit()
    res = c.post("/api/v3/pairing/consume", json={"code": code})
    assert res.status_code == 410
    assert "过期" in res.json()["detail"]


def test_invalid_code_rejected(client):
    c, _, _ = client
    res = c.post("/api/v3/pairing/consume", json={"code": "ZZZZ-ZZZZ"})
    assert res.status_code == 404
    res = c.post("/api/v3/pairing/consume", json={"code": "短"})
    assert res.status_code == 400


def test_public_host_rejected(client):
    c, _, _ = client
    code = _new_code(client)
    res = c.post("/api/v3/pairing/consume",
                 headers={"Host": "203.0.113.9"},
                 json={"code": code})
    assert res.status_code == 403
    # 未被公网请求烧掉：私网 host 仍可兑换
    res2 = c.post("/api/v3/pairing/consume", json={"code": code})
    assert res2.status_code == 200


def test_device_token_auth_and_instant_revoke(client):
    c, _, _ = client
    code = _new_code(client)
    tok = c.post("/api/v3/pairing/consume", json={
        "code": code, "device_name": "iPhone"}).json()["token"]
    auth = {"Authorization": f"Bearer {tok}"}

    ping = c.get("/api/ping", headers=auth)
    assert ping.status_code == 200
    assert ping.json()["device"] == "iPhone"

    devices = c.get("/api/v3/pairing/devices", headers=auth).json()["devices"]
    assert any(d["device_name"] == "iPhone" and d["active"] for d in devices)

    did = devices[0]["id"]
    rev = c.delete(f"/api/v3/pairing/devices/{did}", headers=ADMIN)
    assert rev.status_code == 200
    # 撤销立即失效：缓存已在锁内清除，不允许 TTL 残留窗口
    assert c.get("/api/ping", headers=auth).status_code == 401


def test_revoke_other_user_device_404(client):
    c, _, engine = client
    code = _new_code(client)
    c.post("/api/v3/pairing/consume", json={"code": code})
    with engine.connect() as conn:
        conn.execute(text("UPDATE paired_devices SET user_id='other'"))
        conn.commit()
    assert c.delete("/api/v3/pairing/devices/1", headers=ADMIN).status_code == 404


def test_qr_value_prefers_lan_url(client):
    c, _, _ = client
    res = c.post("/api/v3/pairing/code", headers=ADMIN).json()
    if res["pairing_urls"]:
        assert res["qr_value"].startswith("http://")
        assert "/xianyu/m/pair?code=" in res["qr_value"]
        assert res["qr_value"] == res["pairing_urls"][0]
    else:
        assert res["qr_value"] == res["code"]
        assert res["note"]


@pytest.mark.parametrize("host,expect", [
    ("10.0.0.5", True), ("192.168.1.10", True),
    ("100.64.5.6", True),      # Tailscale CGNAT 段
    ("127.0.0.1", True), ("localhost", True), ("testserver", True),
    ("8.8.8.8", False), ("203.0.113.9", False),
    ("example.com", False), ("", False),
])
def test_is_private_host(host, expect):
    assert is_private_host(host) is expect


def test_normalize_code():
    assert normalize_code(" abcd-efgh ") == "ABCDEFGH"
