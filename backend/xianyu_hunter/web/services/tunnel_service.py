# backend/xianyu_hunter/web/services/tunnel_service.py
"""内网穿透服务：委托给具体 provider 实现。

设计决策：
- TunnelService 作为薄封装，持有当前 provider 实例并委托生命周期管理
- provider 选择由配置驱动（yaml_config.TunnelConfig.provider）
- 切换 provider 时需先 stop 当前隧道再创建新 provider
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from typing import Optional

from xianyu_hunter.infra.yaml_config import get_config
from xianyu_hunter.web.services.tunnel_providers import (
    TunnelProvider,
    create_provider,
)

logger = logging.getLogger(__name__)

# 串行化 start/stop 生命周期，避免启停并发时 Tailscale/子进程操作互相踩踏；
# _remote_access_owner 标记当前持有远程门控的服务实例，旧服务的异步 stop 不会
# 覆盖新服务刚开启的门控状态。
_LIFECYCLE_LOCK = threading.RLock()
_remote_access_owner: "TunnelService | None" = None


class TunnelService:
    """隧道生命周期管理（委托给 provider）"""

    def __init__(
        self,
        local_port: int = 8000,
        on_started: Callable[[str, str, int], None] | None = None,
    ):
        self._local_port = local_port
        self._provider: Optional[TunnelProvider] = None
        self._provider_name: str = ""
        self._on_started = on_started
        # 最近一次同步远程门控是否成功（供 API 响应暴露给前端/排障）
        self.remote_access_sync_ok: bool = True

    def _resolve_port(self) -> int:
        """解析实际本地端口：环境变量 > yaml tunnel.local_port > yaml server.port"""
        # 环境变量优先：__main__.py web 命令 --port 启动时设置
        env_port = os.environ.get("XH_WEB_PORT")
        if env_port:
            try:
                return int(env_port)
            except ValueError:
                logger.warning(f"XH_WEB_PORT 非法值: {env_port}，忽略")

        cfg = get_config().tunnel
        if cfg.local_port > 0:
            return cfg.local_port
        # 回退到 server.port
        return get_config().server.port

    def _ensure_provider(self) -> TunnelProvider:
        """按当前配置创建/复用 provider 实例"""
        cfg = get_config().tunnel
        provider_name = cfg.provider

        # 配置未变且 provider 已存在：复用
        if self._provider is not None and self._provider_name == provider_name:
            return self._provider

        # 切换 provider：先停止旧实例，并关闭旧隧道持有的门控（新 provider 启动失败时保持关闭）
        if self._provider is not None:
            self._provider.stop()
            self._provider = None
            self._release_remote_access()

        port = self._resolve_port()
        # 按 provider 类型传递专属参数
        kwargs: dict = {"binary_path": cfg.binary_path}
        if provider_name == "cpolar":
            from xianyu_hunter.web.services.tunnel_credentials import get_cpolar_authtoken
            kwargs["authtoken"] = get_cpolar_authtoken()
        elif provider_name == "tailscale":
            # 路径区分模式：path_prefix 非空时启用多应用路径前缀
            kwargs["path_prefix"] = cfg.path_prefix
        elif provider_name == "cloudflare":
            # Named Tunnel 参数：quick 模式下这些值被忽略
            kwargs.update(
                tunnel_mode=cfg.tunnel_mode,
                tunnel_name=cfg.tunnel_name,
                tunnel_id=cfg.tunnel_id,
                credentials_file=cfg.credentials_file,
                hostname=cfg.hostname,
                cert_file=cfg.cert_file,
            )

        self._provider = create_provider(provider_name, port, **kwargs)
        self._provider_name = provider_name
        return self._provider

    @property
    def status(self) -> str:
        """返回隧道状态：running / stopped"""
        if self._provider is None:
            return "stopped"
        return self._provider.status

    @property
    def public_url(self) -> Optional[str]:
        if self._provider is None:
            return None
        return self._provider.public_url

    @property
    def provider_name(self) -> str:
        """当前 provider 名称（供 API 返回）"""
        return self._provider_name

    @staticmethod
    def _sync_remote_access(enabled: bool) -> bool:
        """同步进程内远程访问运行态门控；失败记录日志并返回 False（不阻断隧道生命周期）。"""
        try:
            from xianyu_hunter.config import set_runtime_remote_access_enabled
            set_runtime_remote_access_enabled(enabled)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"同步远程访问开关失败(enabled={enabled}): {exc}")
            return False

    def _claim_remote_access(self) -> None:
        """标记当前服务为门控持有者并打开远程访问运行态门控。"""
        global _remote_access_owner
        _remote_access_owner = self
        self.remote_access_sync_ok = self._sync_remote_access(True)

    def _release_remote_access(self) -> None:
        """关闭门控；仅当没有更新的服务实例接管门控时才允许关闭。

        旧 TunnelService（如保存配置后被异步 stop 的实例）可能晚于新服务启动才
        执行到这里，若它无条件关闭会把新隧道刚打开的门控覆盖成 403。
        """
        global _remote_access_owner
        if _remote_access_owner is self or _remote_access_owner is None:
            _remote_access_owner = None
            self.remote_access_sync_ok = self._sync_remote_access(False)

    def start(self) -> str:
        """启动隧道，返回公网 HTTPS URL，并开启进程内远程访问门控"""
        with _LIFECYCLE_LOCK:
            provider = self._ensure_provider()
            public_url = provider.start()
            # provider 启动成功才放行远程访问，避免失败时错误开放门控
            self._claim_remote_access()
            if self._on_started:
                try:
                    self._on_started(self._provider_name, public_url, self._resolve_port())
                except Exception as exc:
                    logger.warning(f"隧道已启动，但启动通知调度失败: {exc}")
            return public_url

    def stop(self) -> None:
        """停止隧道并关闭进程内远程访问门控（Tailscale 路径模式无法删除路由，门控是唯一拦截）"""
        with _LIFECYCLE_LOCK:
            try:
                if self._provider:
                    self._provider.stop()
            finally:
                self._release_remote_access()
