# backend/xianyu_hunter/web/middleware/request_origin.py
"""请求来源判定与 /xianyu 命名空间路径归一化（鉴权与远程门控共用）。

集中在这里避免 `remote_guard` 与 `auth` 两个中间件出现：
- 代理头识别口径不一致（一个认 cf-connecting-ip/x-real-ip，另一个只认 XFF）；
- /xianyu 前缀剥离规则不一致（如 /xianyuabc 之类的边界路径）。
"""
from __future__ import annotations

import ipaddress
from typing import Any

# 代理写入真实客户端 IP 的头，按可信优先级排列。
PROXY_IP_HEADERS = ("cf-connecting-ip", "x-real-ip", "x-forwarded-for")
_LOCAL_HOSTS = frozenset({"localhost", "testclient"})


def is_loopback_host(host: str) -> bool:
    """判定主机名/IP 是否回环地址（含 IPv6 ::1 与 localhost/testclient）。"""
    if host in _LOCAL_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def peer_host(request: Any) -> str:
    return request.client.host if request.client else ""


def forwarded_ip(request: Any) -> str:
    """只信任本机反代写入的来源头；直连公网/LAN 一律用 TCP peer，防伪造绕过限流。

    多级 XFF 取最左（客户端）值；Cloudflare Tunnel 的 cloudflared 在本机，
    因此仍能读取 CF/XFF 头拿到真实客户端 IP。
    """
    peer = peer_host(request)
    if not is_loopback_host(peer):
        return peer
    for header in PROXY_IP_HEADERS:
        value = request.headers.get(header, "")
        if value:
            return value.split(",")[0].strip()
    return peer


def is_remote_request(request: Any) -> bool:
    """是否为远程/代理来源请求。

    远端 peer 一律视为远程；本机 peer 只要携带任一代理来源头也视为远程，
    由远程门控统一决定是否放行与限流。
    """
    peer = peer_host(request)
    if not is_loopback_host(peer):
        return True
    return any(request.headers.get(header) for header in PROXY_IP_HEADERS)


def is_loopback_client(request: Any) -> bool:
    """是否可视为本机回环客户端（用于写端点免认证判定）。

    对端必须回环，且所有出现的代理来源头首段都为回环地址；
    只要任一来源头携带非回环 IP（隧道/反代转发远程用户）即判定为非回环。
    """
    if not is_loopback_host(peer_host(request)):
        return False
    for header in PROXY_IP_HEADERS:
        value = request.headers.get(header, "")
        if not value:
            continue
        origin = value.split(",")[0].strip()
        if origin and not is_loopback_host(origin):
            return False
    return True


def normalize_path(path: str) -> str:
    """域名模式归一化：/xianyu/api/X -> /api/X，/xianyu -> /。"""
    if path == "/xianyu":
        return "/"
    if path.startswith("/xianyu/"):
        return path[len("/xianyu"):]
    return path