# tests/test_api_tunnel.py
"""Tunnel API 端点测试"""
import pytest
from unittest.mock import MagicMock, patch


@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from xianyu_hunter.web.app import create_app
    return TestClient(create_app())


def test_tunnel_status_initial(client):
    """GET /api/tunnel/status 未启动时返回 stopped"""
    with patch("xianyu_hunter.web.routes.api_tunnel.get_tunnel_service") as mock_get:
        svc = MagicMock()
        svc.status = "stopped"
        svc.public_url = None
        svc.provider_name = "cloudflare"
        svc.remote_access_sync_ok = True
        mock_get.return_value = svc
        resp = client.get("/api/tunnel/status")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "stopped"
    assert data["public_url"] is None
    assert isinstance(data["remote_access_enabled"], bool)
    assert data["remote_access_sync_ok"] is True


def test_tunnel_start(client):
    """POST /api/tunnel/start 启动隧道并返回公网 URL"""
    with patch("xianyu_hunter.web.routes.api_tunnel.get_tunnel_service") as mock_get:
        svc = MagicMock()
        svc.start.return_value = "https://test.trycloudflare.com"
        svc.status = "running"
        svc.public_url = "https://test.trycloudflare.com"
        svc.provider_name = "cloudflare"
        svc.remote_access_sync_ok = True
        mock_get.return_value = svc
        resp = client.post("/api/tunnel/start")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "running"
    assert data["public_url"] == "https://test.trycloudflare.com"
    assert "warning" not in data


def test_tunnel_start_prefers_start_return_value_for_public_url(client):
    """start() 返回的 URL 应直接进入响应，不依赖 provider 属性是否已同步更新。"""
    with patch("xianyu_hunter.web.routes.api_tunnel.get_tunnel_service") as mock_get:
        svc = MagicMock()
        svc.start.return_value = "https://from-return.example.ts.net/xianyu/"
        svc.status = "running"
        svc.public_url = None
        svc.provider_name = "tailscale"
        svc.remote_access_sync_ok = True
        mock_get.return_value = svc
        resp = client.post("/api/tunnel/start")
    assert resp.status_code == 200
    assert resp.json()["public_url"] == "https://from-return.example.ts.net/xianyu/"


def test_tunnel_start_warns_when_remote_access_sync_failed(client):
    with patch("xianyu_hunter.web.routes.api_tunnel.get_tunnel_service") as mock_get:
        svc = MagicMock()
        svc.start.return_value = "https://test.trycloudflare.com"
        svc.status = "running"
        svc.public_url = "https://test.trycloudflare.com"
        svc.provider_name = "cloudflare"
        svc.remote_access_sync_ok = False
        mock_get.return_value = svc
        resp = client.post("/api/tunnel/start")
    assert resp.status_code == 200
    data = resp.json()
    assert data["remote_access_sync_ok"] is False
    assert "warning" in data


def test_tunnel_stop(client):
    """POST /api/tunnel/stop 停止隧道"""
    with patch("xianyu_hunter.web.routes.api_tunnel.get_tunnel_service") as mock_get:
        svc = MagicMock()
        svc.status = "stopped"
        svc.public_url = None
        svc.provider_name = "cloudflare"
        svc.remote_access_sync_ok = True
        mock_get.return_value = svc
        resp = client.post("/api/tunnel/stop")
    assert resp.status_code == 200
    assert resp.json()["status"] == "stopped"
