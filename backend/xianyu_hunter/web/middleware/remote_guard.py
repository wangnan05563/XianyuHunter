"""T06892：远程访问门控、进程内限流与日志脱敏。

为什么独立于 BearerAuthMiddleware：
- 鉴权回答「你是谁」，本中间件回答「你从哪里来、是否允许远程访问、请求是否过量」；
- 在 auth 之前拦截，避免公网扫描/暴力尝试消耗 session 校验与数据库连接。
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Deque

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

# 即使关闭远程访问，也必须放行的入口：隧道引导/健康检查/登录页，否则用户无法自助开启。
# 另外豁免 Vite 构建产物与 PWA 静态文件：远程限流只约束 API/业务请求，
# 不能把页面壳和 JS/CSS 也算进配额，否则首屏并发就会触发 429、连懒加载 chunk 都拿不到。
# 注意：裸 "/" 不能放进下面按 startswith 匹配的前缀列表，否则会匹配所有路径；
# SPA 根壳与根目录静态文件放在 _REMOTE_GATE_EXEMPT_EXACT 中做精确匹配。
_REMOTE_GATE_EXEMPT = (
    "/healthz",
    "/api/tunnel/status",
    "/api/tunnel/start",
    "/api/tunnel/stop",
    "/api/auth/login",
    "/api/auth/verify",
    "/api/auth/me",
    "/api/auth/health/unified",
    "/api/about",
    "/static/",
    "/assets/",
    "/workbox-",
    "/.well-known/",
)
_REMOTE_GATE_EXEMPT_EXACT = frozenset({
    "/",
    "/index.html",
    "/favicon.ico",
    "/manifest.webmanifest",
    "/sw.js",
    "/registerSW.js",
    "/apple-touch-icon.png",
    "/apple-touch-icon-precomposed.png",
    "/icon.svg",
})
_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})

_SENSITIVE_PATTERNS = (
    re.compile(r"(?i)(authorization\s*[:=]\s*)(bearer\s+)?[^\s,;]+"),
    # Cookie 头通常包含多个 pair（空格分隔/分号结尾），必须整段掩掉，避免只掩第一个键。
    re.compile(r"(?i)(cookie\s*[:=]\s*)((?:(?!\s+https?://)[^\r\n])*)"),
    re.compile(r"(?i)((?:token|password|passwd|secret|api[_-]?key)\s*[:=]\s*)[^\s,;]+"),
    re.compile(r"(?i)([?&](?:token|password|secret|api[_-]?key)=)[^&\s]+"),
)


def redact_sensitive(text: str) -> str:
    """把日志/错误消息里的凭据值替换成 ***，保留键名便于排障。"""
    if not text:
        return text
    redacted = text
    for pattern in _SENSITIVE_PATTERNS:
        def _keep_key(match: re.Match[str]) -> str:
            return f"{match.group(1)}***"
        redacted = pattern.sub(_keep_key, redacted)
    return redacted


class _RemoteRateLimiter:
    """按来源 IP 的 60 秒滑动窗口；只用于远程请求，本地请求不进限流。"""

    def __init__(self, limit_per_minute: int) -> None:
        self._limit = max(1, int(limit_per_minute))
        self._window_seconds = 60.0
        self._events: dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def check(self, key: str, now: float | None = None) -> tuple[bool, int]:
        current = time.monotonic() if now is None else now
        with self._lock:
            bucket = self._events.setdefault(key, deque())
            cutoff = current - self._window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self._limit:
                retry_after = max(1, int(self._window_seconds - (current - bucket[0])))
                return False, retry_after
            bucket.append(current)
            return True, 0


def _peer_host(request: Request) -> str:
    return request.client.host if request.client else ""


def _forwarded_ip(request: Request) -> str:
    """只信任本机反代写入的来源头；直连公网/LAN 一律用 TCP peer，防伪造绕过限流。

    多级 XFF 取最左（客户端）值；Cloudflare Tunnel 的 cloudflared 在本机，
    因此仍能读取 CF/XFF 头拿到真实客户端 IP。
    """
    peer = _peer_host(request)
    if peer not in _LOCAL_HOSTS:
        return peer
    for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for"):
        value = request.headers.get(header, "")
        if value:
            return value.split(",")[0].strip()
    return peer


def _is_remote_request(request: Request) -> bool:
    peer = _peer_host(request)
    if peer not in _LOCAL_HOSTS:
        return True
    return any(
        request.headers.get(header)
        for header in ("cf-connecting-ip", "x-real-ip", "x-forwarded-for")
    )


def _normalize_path(path: str) -> str:
    """域名模式归一化：/xianyu/api/X -> /api/X，/xianyu -> /。与鉴权中间件同口径。"""
    if path == "/xianyu":
        return "/"
    if path.startswith("/xianyu/"):
        return path[len("/xianyu"):]
    return path


def _is_exempt(path: str) -> bool:
    norm_path = _normalize_path(path)
    if norm_path in _REMOTE_GATE_EXEMPT_EXACT:
        return True
    return any(
        norm_path == prefix or norm_path.startswith(prefix)
        for prefix in _REMOTE_GATE_EXEMPT
    )


class RemoteGuardMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        *,
        enabled: bool | Callable[[], bool],
        limit_per_minute: int,
    ) -> None:
        super().__init__(app)
        # 支持传入布尔值（测试/固定开关）或 getter（生产环境实时读取 Settings 单例）
        self._enabled = enabled
        self._limiter = _RemoteRateLimiter(limit_per_minute)

    def _is_enabled(self) -> bool:
        if callable(self._enabled):
            try:
                return bool(self._enabled())
            except Exception:
                # 读取开关异常时按关闭处理（fail-closed），避免误放开远程访问
                return False
        return bool(self._enabled)

    async def dispatch(self, request: Request, call_next):
        if not _is_remote_request(request) or _is_exempt(request.url.path):
            return await call_next(request)

        ip = _forwarded_ip(request) or "unknown"
        if not self._is_enabled():
            return JSONResponse(
                status_code=403,
                content={
                    "detail": "远程访问未开启。请在「内网穿透」页启动隧道并开启远程访问，或在本机使用。",
                    "code": "REMOTE_ACCESS_DISABLED",
                },
            )

        allowed, retry_after = self._limiter.check(ip)
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "请求过于频繁，请稍后再试", "code": "REMOTE_RATE_LIMITED"},
                headers={"Retry-After": str(retry_after)},
            )
        return await call_next(request)


def setup_remote_guard_middleware(app: FastAPI) -> None:
    """注册远程门控；并把 loguru 输出统一过一遍脱敏。"""
    from loguru import logger

    from xianyu_hunter.config import get_settings

    settings = get_settings()
    limit = int(getattr(settings, "remote_rate_limit_per_minute", 600) or 600)

    def _remote_access_enabled() -> bool:
        # 每次请求实时读取单例：隧道启动/停止热更新开关后无需重启服务
        return bool(getattr(get_settings(), "remote_access_enabled", False))

    # patcher 在每条日志格式化前生效，覆盖异常栈之外的 message/extra。
    def _patcher(record) -> None:
        record["message"] = redact_sensitive(str(record.get("message", "")))

    logger.configure(patcher=_patcher)
    app.add_middleware(
        RemoteGuardMiddleware,
        enabled=_remote_access_enabled,
        limit_per_minute=limit,
    )
