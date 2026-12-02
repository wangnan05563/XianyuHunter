"""基于 secrets 通道的本地数据加密封装（Fernet）

为什么单独抽一层：
- Cookie JSON / last_login 列表是"整份档案"，不适合逐条塞进 keyring；
- keyring 只保存一个短数据密钥，档案本体用 Fernet 加密落盘；
- keyring 不可用时，secrets 的 fallback 已优先切到 Windows DPAPI，仍保持同一接口。

安全边界：Fernet 密钥保存在系统密钥库（或 DPAPI 回退存储）中，密文文件即使被拷走，
在另一台机器/另一个 Windows 用户下不可解密。非 Windows 且 keyring 不可用时，
secrets fallback 仍是 base64，此时本模块只提供"防误看"级别保护，调用方会记录警告。
"""
from __future__ import annotations

import json
from typing import Any

from xianyu_hunter.infra import secrets as secret_store
from xianyu_hunter.infra.logger import get_logger

logger = get_logger()

_FORMAT = "xh-secret-box-v1"
_ALG = "fernet"

try:
    from cryptography.fernet import Fernet, InvalidToken
    CRYPTO_AVAILABLE = True
except ImportError:  # pragma: no cover - 依赖缺失时由调用方降级并记录警告
    CRYPTO_AVAILABLE = False
    Fernet = None  # type: ignore[assignment,misc]
    InvalidToken = Exception  # type: ignore[assignment,misc]


def is_envelope(payload: Any) -> bool:
    """判断 JSON 对象是否为本模块的密文信封"""
    return (
        isinstance(payload, dict)
        and payload.get("format") == _FORMAT
        and payload.get("alg") == _ALG
        and isinstance(payload.get("data"), str)
    )


def _data_key() -> bytes | None:
    """读取或创建 Fernet 数据密钥（密钥本体只存在 secrets 通道）"""
    if not CRYPTO_AVAILABLE:
        return None
    raw = secret_store.get_secret(secret_store.KEY_COOKIE_STORE_DATA)
    if raw:
        try:
            key = raw.encode("ascii")
            Fernet(key)  # 提前校验，避免坏 key 在写档案时才炸
            return key
        except Exception:
            logger.error("Cookie 数据密钥损坏，无法解密既有档案；请清理后重新登录")
            return None

    key = Fernet.generate_key()
    secret_store.set_secret(secret_store.KEY_COOKIE_STORE_DATA, key.decode("ascii"))
    logger.info("已生成 Cookie 档案加密数据密钥")
    return key


def encrypt_payload(payload: Any) -> dict[str, str] | None:
    """把任意可 JSON 序列化的档案加密为信封；不可用时返回 None 由调用方降级"""
    key = _data_key()
    if key is None:
        return None
    try:
        plaintext = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        token = Fernet(key).encrypt(plaintext).decode("ascii")
        return {"format": _FORMAT, "alg": _ALG, "data": token}
    except Exception:
        logger.error("档案加密失败", exc_info=True)
        return None


def decrypt_payload(envelope: Any) -> Any | None:
    """解密信封；格式不符/密钥缺失/密文被篡改时统一返回 None（失败关闭）"""
    if not is_envelope(envelope):
        return None
    key = _data_key()
    if key is None:
        return None
    try:
        plaintext = Fernet(key).decrypt(envelope["data"].encode("ascii"))
        return json.loads(plaintext.decode("utf-8"))
    except (InvalidToken, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        logger.error("Cookie 档案解密失败：密文损坏或数据密钥不匹配")
        return None
    except Exception:
        logger.error("Cookie 档案解密失败", exc_info=True)
        return None
