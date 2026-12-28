from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from xianyu_hunter.domain.events import EventType
from xianyu_hunter.web.services import tunnel_notifications, tunnel_service as tunnel_service_module
from xianyu_hunter.web.services.tunnel_service import TunnelService


@pytest.fixture(autouse=True)
def _stub_remote_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离运行态远程访问开关与模块级门控持有者，避免单测之间互相污染。"""
    from xianyu_hunter import config
    monkeypatch.setattr(config, "set_runtime_remote_access_enabled", lambda _enabled: None)
    monkeypatch.setattr(tunnel_service_module, "_remote_access_owner", None)


@pytest.fixture
def tunnel_service():
    """构造 TunnelService 实例，mock 掉 provider 创建。"""
    service = TunnelService(local_port=8001)
    provider = MagicMock()
    provider.status = "stopped"
    provider.public_url = None
    provider.start.return_value = "https://abc123.trycloudflare.com"
    service._provider = provider
    service._provider_name = "cloudflare"
    # 避免 start() 读取真实配置创建新 provider 替换 mock
    service._ensure_provider = lambda: provider
    return service


def test_tunnel_service_initial_state() -> None:
    service = TunnelService()
    assert service.status == "stopped"
    assert service.public_url is None


def test_tunnel_service_start_assigns_url(tunnel_service) -> None:
    url = tunnel_service.start()
    assert url.startswith("https://")
    tunnel_service._provider.start.assert_called_once()


def test_tunnel_service_stop_clears_state(tunnel_service) -> None:
    tunnel_service.stop()
    tunnel_service._provider.stop.assert_called_once()


def _record_remote_access(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    from xianyu_hunter import config
    calls: list[bool] = []
    monkeypatch.setattr(config, "set_runtime_remote_access_enabled", calls.append)
    return calls


def test_start_enables_remote_access(tunnel_service, monkeypatch: pytest.MonkeyPatch) -> None:
    """隧道启动成功后必须打开远程访问运行态门控，否则公网请求仍被门控 403。"""
    calls = _record_remote_access(monkeypatch)

    tunnel_service.start()

    assert calls == [True]
    assert tunnel_service.remote_access_sync_ok is True


def test_start_failure_does_not_enable_remote_access(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_remote_access(monkeypatch)
    provider = Mock()
    provider.start.side_effect = RuntimeError("tailscale not logged in")
    service = TunnelService()
    service._provider = provider
    service._provider_name = "tailscale"
    service._ensure_provider = lambda: provider

    with pytest.raises(RuntimeError):
        service.start()

    assert calls == []


def test_stop_disables_remote_access(monkeypatch: pytest.MonkeyPatch) -> None:
    """停止隧道必须关闭门控，即使 Tailscale 路径模式下 Funnel 路由无法被删除。"""
    calls = _record_remote_access(monkeypatch)
    provider = Mock()
    service = TunnelService()
    service._provider = provider
    service._provider_name = "tailscale"

    service.stop()

    provider.stop.assert_called_once()
    assert calls == [False]


def test_stop_without_provider_still_disables_remote_access(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _record_remote_access(monkeypatch)

    TunnelService().stop()

    assert calls == [False]


def test_stale_service_stop_does_not_override_newer_service_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """旧服务异步 stop 晚于新服务 start 完成时，不能用 False 覆盖新隧道已打开的门控。"""
    calls = _record_remote_access(monkeypatch)
    old_service = TunnelService()
    old_service._provider = Mock()
    old_service._provider_name = "tailscale"
    new_service = TunnelService()
    new_service._provider = Mock()
    new_service._provider_name = "tailscale"

    old_service.start()
    new_service.start()
    old_service.stop()

    assert calls == [True, True], "旧服务 stop 不应关闭新服务持有的门控"


def test_provider_switch_stop_failure_keeps_gate_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    """切换 provider 时旧 provider 已停止、新 provider 启动失败，门控必须保持关闭。"""
    calls = _record_remote_access(monkeypatch)
    old_provider = Mock()
    service = TunnelService()
    service._provider = old_provider
    service._provider_name = "tailscale"
    service._resolve_port = lambda: 8001

    config = Mock()
    config.tunnel.provider = "cloudflare"
    config.tunnel.binary_path = ""
    config.tunnel.tunnel_mode = "quick"
    config.tunnel.tunnel_name = ""
    config.tunnel.tunnel_id = ""
    config.tunnel.credentials_file = ""
    config.tunnel.hostname = ""
    config.tunnel.cert_file = ""
    monkeypatch.setattr(tunnel_service_module, "get_config", lambda: config)
    monkeypatch.setattr(
        tunnel_service_module,
        "create_provider",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("provider unavailable")),
    )

    with pytest.raises(RuntimeError):
        service._ensure_provider()

    old_provider.stop.assert_called_once()
    assert calls == [False]
    assert service._provider is None


def test_sync_failure_is_reported_in_sync_flag(tunnel_service, monkeypatch: pytest.MonkeyPatch) -> None:
    """门控同步抛异常时不阻断隧道启动，但 remote_access_sync_ok 必须为 False。"""
    from xianyu_hunter import config

    def _boom(_enabled: bool) -> None:
        raise RuntimeError("config unavailable")

    monkeypatch.setattr(config, "set_runtime_remote_access_enabled", _boom)

    assert tunnel_service.start() == "https://abc123.trycloudflare.com"
    assert tunnel_service.remote_access_sync_ok is False


def test_tunnel_service_status_reflects_provider(tunnel_service) -> None:
    tunnel_service._provider.status = "running"
    assert tunnel_service.status == "running"
    tunnel_service._provider.status = "stopped"
    assert tunnel_service.status == "stopped"


def test_tunnel_service_public_url_reflects_provider(tunnel_service) -> None:
    tunnel_service._provider.public_url = "https://test.trycloudflare.com"
    assert tunnel_service.public_url == "https://test.trycloudflare.com"


@pytest.mark.parametrize(
    ("provider_name", "public_url"),
    [
        ("cloudflare", "https://example.trycloudflare.com"),
        ("cpolar", "https://example.cpolar.top"),
        ("tailscale", "https://xianyu-hunter.example.ts.net"),
    ],
)
def test_start_notifies_once_after_provider_returns_public_url(
    provider_name: str,
    public_url: str,
) -> None:
    on_started = Mock()
    provider = Mock()
    provider.start.return_value = public_url
    service = TunnelService(on_started=on_started)
    service._provider_name = provider_name

    with (
        patch.object(service, "_ensure_provider", return_value=provider),
        patch.object(service, "_resolve_port", return_value=8001),
    ):
        result = service.start()

    assert result == public_url
    on_started.assert_called_once_with(
        provider_name,
        public_url,
        8001,
    )


def test_notification_failure_does_not_fail_tunnel_start() -> None:
    def fail_notification(*_args) -> None:
        raise RuntimeError("notification unavailable")

    provider = Mock()
    provider.start.return_value = "https://xianyu-hunter.example.ts.net"
    service = TunnelService(on_started=fail_notification)
    service._provider_name = "tailscale"

    with (
        patch.object(service, "_ensure_provider", return_value=provider),
        patch.object(service, "_resolve_port", return_value=8001),
    ):
        assert service.start() == "https://xianyu-hunter.example.ts.net"


def test_notification_worker_sends_tunnel_event_to_enabled_notifiers() -> None:
    hub = Mock()
    hub.send = AsyncMock(return_value=[])
    container = Mock(notifier_hub=hub)

    with patch("xianyu_hunter.web.deps.get_container", return_value=container):
        tunnel_notifications.send_tunnel_started_notification(
            "tailscale",
            "https://xianyu-hunter.example.ts.net",
            8001,
        )

    event = hub.send.await_args.args[0]
    assert event.type == EventType.TUNNEL_STARTED
    assert event.payload["provider_label"] == "Tailscale Funnel"
    assert event.payload["public_url"] == "https://xianyu-hunter.example.ts.net"
    assert event.payload["action_url"] == "https://xianyu-hunter.example.ts.net"
