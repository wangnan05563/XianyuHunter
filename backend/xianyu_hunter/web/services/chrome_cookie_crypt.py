"""Chromium Cookie 加密值（v10）读写

Chrome/Edge v80+ 将 Cookie 值以 ``v10`` 前缀 + AES-256-GCM 写入
``Cookies.encrypted_value``；AES 主密钥保存在 User Data 根目录的
``Local State``，其 ``os_crypt.encrypted_key`` 去掉 ``DPAPI`` 前缀后
由 Windows DPAPI 保护。

本项目只在确定能拿到主密钥时才写加密列；拿不到密钥时保持明文
``value``，绝不把应用层 Fernet 密文塞进 Chromium 列冒充浏览器密文。
"""
from __future__ import annotations

import base64
import json
import logging
import os
from pathlib import Path

from xianyu_hunter.infra import secrets

logger = logging.getLogger(__name__)

V10_PREFIX = b"v10"
_NONCE_BYTES = 12


def load_master_key(user_data_dir: Path) -> bytes | None:
    """读取并解密 Chromium 的 AES-256-GCM 主密钥；不可用时返回 None"""
    local_state = Path(user_data_dir) / "Local State"
    if not local_state.exists():
        return None
    try:
        raw = json.loads(local_state.read_text(encoding="utf-8"))
        key_b64 = raw.get("os_crypt", {}).get("encrypted_key", "")
        if not key_b64:
            return None
        key = base64.b64decode(key_b64)
        if key.startswith(b"DPAPI"):
            key = key[5:]
        key = secrets.dpapi_unprotect(key)
        if not key or len(key) != 32:
            return None
        return key
    except (OSError, ValueError, TypeError) as exc:
        logger.debug("读取 Chromium Cookie 主密钥失败: %s", exc)
        return None


def encrypt_value(key: bytes, value: str) -> bytes | None:
    """把明文 Cookie 值加密为 Chromium v10 格式；失败返回 None"""
    if not key or len(key) != 32:
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(_NONCE_BYTES)
        ciphertext = AESGCM(key).encrypt(nonce, value.encode("utf-8"), None)
        return V10_PREFIX + nonce + ciphertext
    except Exception as exc:  # noqa: BLE001
        logger.debug("Chromium Cookie 加密失败: %s", exc)
        return None


def decrypt_value(key: bytes, blob: bytes | None) -> str | None:
    """解密 Chromium v10 Cookie 值；非 v10 或失败返回 None"""
    if not key or len(key) != 32 or not blob:
        return None
    raw = bytes(blob)
    if not raw.startswith(V10_PREFIX):
        return None
    payload = raw[len(V10_PREFIX):]
    if len(payload) <= _NONCE_BYTES:
        return None
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        plain = AESGCM(key).decrypt(payload[:_NONCE_BYTES], payload[_NONCE_BYTES:], None)
        return plain.decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        logger.debug("Chromium Cookie 解密失败: %s", exc)
        return None


def master_key_for_cookie_db(cookie_db: Path) -> bytes | None:
    """按 ``<User Data>/Default/Network/Cookies`` 反推 User Data 根目录"""
    path = Path(cookie_db)
    if len(path.parents) < 3:
        return None
    return load_master_key(path.parents[2])
