"""request_origin 公共来源判定 / 路径归一化测试。"""
from types import SimpleNamespace

from xianyu_hunter.web.middleware.request_origin import (
    forwarded_ip,
    is_loopback_client,
    is_loopback_host,
    is_remote_request,
    normalize_path,
)


def _request(peer: str, headers: dict[str, str] | None = None):
    lower_headers = {k.lower(): v for k, v in (headers or {}).items()}
    return SimpleNamespace(
        client=SimpleNamespace(host=peer) if peer else None,
        headers=lower_headers,
    )


def test_normalize_path_namespace_boundaries() -> None:
    assert normalize_path("/xianyu") == "/"
    assert normalize_path("/xianyu/") == "/"
    assert normalize_path("/xianyu/api/tunnel/status") == "/api/tunnel/status"
    # 非命名空间前缀不得被误切（旧鉴权实现 path.startswith("/xianyu") 会切成 "abc"）
    assert normalize_path("/xianyuabc") == "/xianyuabc"


def test_loopback_host_supports_ipv6_and_localhost() -> None:
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("127.0.0.2")
    assert is_loopback_host("::1")
    assert is_loopback_host("localhost")
    assert not is_loopback_host("203.0.113.9")


def test_remote_request_for_any_proxy_header() -> None:
    for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
        req = _request("127.0.0.1", {header: "203.0.113.9"})
        assert is_remote_request(req) is True, header
        assert forwarded_ip(req) == "203.0.113.9", header


def test_loopback_client_accepts_loopback_proxy_origin_and_rejects_remote() -> None:
    assert is_loopback_client(_request("127.0.0.1")) is True
    assert is_loopback_client(_request("127.0.0.1", {"x-forwarded-for": "127.0.0.1"})) is True
    for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
        assert is_loopback_client(
            _request("127.0.0.1", {header: "203.0.113.9, 127.0.0.1"})
        ) is False, header
    assert is_loopback_client(_request("192.168.1.20")) is False