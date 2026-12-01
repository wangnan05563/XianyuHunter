"""FR-33 桌面端与移动端配对服务（T06801）

口径：
- 配对码一次性、短时有效（默认 5 分钟），库内只存 sha256 哈希；
- 兑换成功签发设备令牌（明文仅返回一次），此后请求经 BearerAuth 设备路径鉴权；
- 撤销立即失效：revoke 与 verify 共用一把锁并在锁内清缓存，
  消除「撤销后缓存 TTL 内仍放行」窗口（与 user_manager.verify_session 同法）；
- 默认仅局域网/Tailscale：兑换请求的 Host 必须是私网地址
  （Tailscale CGNAT 100.64.0.0/10 属 is_private），公网地址/域名拒绝。
  ALLOW_PUBLIC 是唯一的放宽开关，保持 False 除非用户显式改配置。
"""
from __future__ import annotations

import hashlib
import ipaddress
import logging
import re
import secrets
import socket
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import text as sa_text

logger = logging.getLogger(__name__)

CODE_TTL_SECONDS = 300
ALLOW_PUBLIC = False
_VERIFY_CACHE_TTL = 60.0
_LAST_SEEN_WRITE_INTERVAL = 300.0

# 去掉易混淆字符（I/O/0/1）的人类可读配对码字母表
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_GROUPS = (4, 4)

# 非 IP 主机名白名单：本机回环别名 + 测试客户端默认 host
_LOCAL_HOSTNAMES = {"localhost", "testserver", "testclient"}

# 私网判定用显式网段表，不用 ipaddress.is_private：
# 后者把 203.0.113.0/24 等文档/测试网段也判为私网（"不可达"≠"局域网"），
# 却不包含 Tailscale 的 CGNAT 100.64.0.0/10 —— 两个语义都会误放行/误拒绝。
_PRIVATE_NETS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "127.0.0.0/8", "169.254.0.0/16",
    "100.64.0.0/10",  # Tailscale CGNAT
    "::1/128", "fe80::/10",
))


class PairingError(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse_dt(value: Any) -> Optional[datetime]:
    """SQLite DateTime 列可能回读为 str 或 naive datetime，统一归一为 aware UTC"""
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def normalize_code(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (raw or "").upper())


def generate_pairing_code() -> str:
    chars = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(sum(_CODE_GROUPS)))
    return "-".join(chars[o:o + n] for o, n in
                    zip([0, _CODE_GROUPS[0]], _CODE_GROUPS))


def is_private_host(host: str) -> bool:
    """兑换请求 Host 是否属局域网/Tailscale（默认仅私网可达的判定核心）"""
    if not host:
        return False
    h = host.strip().strip("[]").lower()
    if h in _LOCAL_HOSTNAMES:
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        # 域名（含隧道公网域名、tailscale MagicDNS 之外的自建域名）默认拒绝
        return False
    return any(ip in net for net in _PRIVATE_NETS)


def lan_ip_candidates() -> list[str]:
    """本机私网 IPv4 列表（配对 URL 用）：hostname 解析 + 默认路由探测双通道"""
    ips: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ipaddress.ip_address(ip).is_private:
                ips.add(ip)
    except OSError:
        pass
    try:
        # 无数据报 socket 探测：不发包，只让内核选出默认路由源地址
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("10.255.255.255", 1))
            ip = probe.getsockname()[0]
            if ipaddress.ip_address(ip).is_private:
                ips.add(ip)
        finally:
            probe.close()
    except OSError:
        pass
    return sorted(ips)


class PairingService:
    def __init__(self, engine) -> None:
        self._engine = engine
        self._lock = threading.RLock()
        # token_hash → (info dict, ts, last_last_seen_write_ts)
        self._verify_cache: dict[str, tuple[dict, float, float]] = {}

    # ---------- 配对码 ----------

    def create_code(self, user_id: str) -> dict:
        code = generate_pairing_code()
        code_hash = hashlib.sha256(normalize_code(code).encode()).hexdigest()
        now = _utcnow()
        expires = now + timedelta(seconds=CODE_TTL_SECONDS)
        with self._lock:
            with self._engine.connect() as conn:
                # 顺带清理：过期或已使用超过 1 天的码行
                conn.execute(sa_text(
                    "DELETE FROM pairing_codes "
                    "WHERE (expires_at < :cut OR used_at IS NOT NULL) AND issued_at < :cut"
                ), {"cut": (now - timedelta(days=1)).isoformat()})
                conn.execute(sa_text(
                    "INSERT INTO pairing_codes (code_hash, user_id, issued_at, expires_at) "
                    "VALUES (:hash, :uid, :issued, :exp)"
                ), {
                    "hash": code_hash, "uid": user_id,
                    "issued": now.isoformat(), "exp": expires.isoformat(),
                })
                conn.commit()
        return {
            "code": code,
            "expires_in": CODE_TTL_SECONDS,
            "expires_at": expires.isoformat(),
        }

    def consume_code(self, code: str, device_name: str, platform: str,
                     host: str) -> dict:
        """移动端兑换配对码 → 一次性使用 + 签发设备令牌。

        返回 {token, device}；token 明文仅在此出现一次，库内只存哈希。
        """
        if not ALLOW_PUBLIC and not is_private_host(host):
            raise PairingError(403, f"配对仅允许局域网/Tailscale 访问（host={host}）")
        norm = normalize_code(code)
        if len(norm) != sum(_CODE_GROUPS):
            raise PairingError(400, "配对码格式不正确")
        code_hash = hashlib.sha256(norm.encode()).hexdigest()
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        now = _utcnow()
        with self._lock:
            with self._engine.connect() as conn:
                row = conn.execute(sa_text(
                    "SELECT user_id, expires_at, used_at FROM pairing_codes "
                    "WHERE code_hash=:hash"
                ), {"hash": code_hash}).fetchone()
                if row is None:
                    raise PairingError(404, "配对码无效")
                if row[2] is not None:
                    raise PairingError(410, "配对码已被使用（一次性）")
                expires = _parse_dt(row[1])
                if expires is None or expires < now:
                    raise PairingError(410, "配对码已过期，请在桌面端重新生成")
                # 先占坑再签发：并发重复兑换第二次读不到未用行
                conn.execute(
                    sa_text("UPDATE pairing_codes SET used_at=:now WHERE code_hash=:hash"),
                    {"now": now.isoformat(), "hash": code_hash},
                )
                conn.execute(sa_text(
                    "INSERT INTO paired_devices (user_id, device_name, platform, token_hash, "
                    "issued_at, last_seen_at, is_active) "
                    "VALUES (:uid, :name, :plat, :thash, :issued, :seen, 1)"
                ), {
                    "uid": row[0], "name": device_name[:64], "plat": platform[:32],
                    "thash": token_hash, "issued": now.isoformat(), "seen": now.isoformat(),
                })
                conn.commit()
                device_id = conn.execute(
                    sa_text("SELECT last_insert_rowid()")).scalar()
        return {
            "token": token,
            "device": {
                "id": int(device_id), "user_id": row[0],
                "device_name": device_name[:64], "platform": platform[:32],
                "issued_at": now.isoformat(),
            },
        }

    # ---------- 设备令牌 ----------

    def verify_token(self, token: str) -> Optional[dict]:
        """校验设备令牌，返回 {user_id, device_id, device_name} 或 None。

        与 revoke 同锁互斥（消除撤销后缓存残留窗口）；last_seen 落库按 5 分钟节流。
        """
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self._lock:
            cached = self._verify_cache.get(token_hash)
            now = _utcnow()
            if cached is not None:
                info, ts, last_write = cached
                if time.time() - ts < _VERIFY_CACHE_TTL:
                    if now.timestamp() - last_write >= _LAST_SEEN_WRITE_INTERVAL:
                        self._touch(token_hash, now)
                        self._verify_cache[token_hash] = (info, ts, now.timestamp())
                    return info
                del self._verify_cache[token_hash]
            with self._engine.connect() as conn:
                row = conn.execute(sa_text(
                    "SELECT user_id, id, device_name FROM paired_devices "
                    "WHERE token_hash=:thash AND is_active=1"
                ), {"thash": token_hash}).fetchone()
                if row is None:
                    return None
                # 严格形状校验：认证旁路宁拒勿错放（非预期类型 = 数据/连接异常）
                if not isinstance(row[0], str) or not isinstance(row[1], int):
                    return None
                info = {"user_id": row[0], "device_id": int(row[1]),
                        "device_name": row[2] if isinstance(row[2], str) else ""}
                self._touch(token_hash, now)
                self._verify_cache[token_hash] = (info, time.time(), now.timestamp())
                return info

    def _touch(self, token_hash: str, now: datetime) -> None:
        try:
            with self._engine.connect() as conn:
                conn.execute(
                    sa_text("UPDATE paired_devices SET last_seen_at=:now "
                            "WHERE token_hash=:thash AND is_active=1"),
                    {"now": now.isoformat(), "thash": token_hash},
                )
                conn.commit()
        except Exception:
            logger.warning("paired device last_seen 更新失败", exc_info=True)

    def list_devices(self, user_id: str) -> list[dict]:
        with self._engine.connect() as conn:
            rows = conn.execute(sa_text(
                "SELECT id, device_name, platform, issued_at, last_seen_at, is_active "
                "FROM paired_devices WHERE user_id=:uid ORDER BY is_active DESC, issued_at DESC"
            ), {"uid": user_id}).fetchall()
        return [{
            "id": r[0], "device_name": r[1], "platform": r[2],
            "issued_at": _parse_dt(r[3]).isoformat() if _parse_dt(r[3]) else None,
            "last_seen_at": _parse_dt(r[4]).isoformat() if _parse_dt(r[4]) else None,
            "active": bool(r[5]),
        } for r in rows]

    def revoke_device(self, device_id: int, user_id: str) -> bool:
        """撤销设备：置失效 + 锁内清缓存 → 后续请求立即 401"""
        now = _utcnow()
        with self._lock:
            with self._engine.connect() as conn:
                res = conn.execute(sa_text(
                    "UPDATE paired_devices SET is_active=0, revoked_at=:now "
                    "WHERE id=:did AND user_id=:uid AND is_active=1"
                ), {"now": now.isoformat(), "did": device_id, "uid": user_id})
                conn.commit()
                if res.rowcount == 0:
                    return False
                stale = [h for h, (info, _ts, _lw) in self._verify_cache.items()
                         if info.get("device_id") == device_id]
                for h in stale:
                    del self._verify_cache[h]
        return True


_service: Optional[PairingService] = None
_service_lock = threading.Lock()


def get_pairing_service() -> PairingService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                from xianyu_hunter.web.services.user_manager import get_user_manager
                _service = PairingService(get_user_manager().engine)
    return _service


def set_pairing_service(service: Optional[PairingService]) -> None:
    """测试/隔离场景注入自定义实例（传 None 复位为惰性单例）"""
    global _service
    with _service_lock:
        _service = service
