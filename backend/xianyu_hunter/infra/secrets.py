"""密钥加密存储（Windows DPAPI / keyring）

设计文档 §5.3：账号 Cookie、推送 Key 等敏感信息本地加密存储。

安全层级：
1. keyring（首选）：Windows DPAPI / macOS Keychain / Linux Secret Service
2. fallback：Windows 优先用当前用户 DPAPI 加密后落盘；非 Windows 或 DPAPI
   不可用时退回 base64（仅防"肉眼误看"，不防"有意读取"，启动时打印警告）
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import stat
from pathlib import Path

# keyring 在 Windows 上使用 Windows Credential Locker，
# 在底层调用 DPAPI 进行加密，绑定当前 Windows 用户账号。
# 跨用户/跨机器不可读，正好满足"个人辅助工具"的安全边界。
try:
    import keyring
    from keyring.errors import NoKeyringError
    KEYRING_AVAILABLE = True
except ImportError:
    KEYRING_AVAILABLE = False
    NoKeyringError = None  # type: ignore[assignment,misc]

from xianyu_hunter.infra.logger import get_logger

logger = get_logger()

# 运行时降级标志：keyring import 成功 ≠ 后端可用
# 为什么需要这个标志：在受限会话（服务账户/SSH/未启动 Credential Locker 服务）中，
# keyring 后端为 fail.Keyring，每次调用都会抛 NoKeyringError。
# 进程生命周期内后端不会变化，所以一旦确认不可用就永久降级到 fallback，
# 避免每次调用都重复抛错并污染日志。
_RUNTIME_BROKEN = False

# 服务名（keyring 中的"应用名"分组）
SERVICE_NAME = "XianyuHunter"

# 已知的敏感键
KEY_SERVERCHAN = "serverchan_send_key"
KEY_PUSHPLUS = "pushplus_token"
KEY_BARK_SERVER = "bark_server"
KEY_BARK_KEY = "bark_key"
# P1-3：新增通知渠道密钥
# key 名与 yaml 字段名保持一致，便于 wire_notifier 同步
KEY_TELEGRAM_TOKEN = "telegram_bot_token"
KEY_TELEGRAM_CHAT = "telegram_chat_id"
KEY_WECOM_WEBHOOK = "wecom_webhook"
KEY_DINGTALK_WEBHOOK = "dingtalk_webhook"
KEY_DINGTALK_SECRET = "dingtalk_secret"
KEY_WEBHOOK_URL = "webhook_url"
KEY_WEBHOOK_TOKEN = "webhook_token"
# ntfy：免费跨平台推送（公共实例 https://ntfy.sh，可自托管）
KEY_NTFY_SERVER = "ntfy_server"
KEY_NTFY_TOPIC = "ntfy_topic"
KEY_NTFY_TOKEN = "ntfy_token"
# AI 服务密钥
KEY_OPENAI_API_KEY = "openai_api_key"
# 快捷预设独立密钥槽；真实值仍由 keyring / DPAPI 保护。
AI_PRESET_KEY_PREFIX = "openai_api_key_preset_"
# Embedding 服务密钥（与 LLM 解耦：DeepSeek 等不支持 /embeddings 时需独立配置）
KEY_EMBEDDING_API_KEY = "embedding_api_key"
# 内网穿透 token：YAML 只保留非敏感配置，token 一律走 secrets
KEY_CPOLAR_AUTHTOKEN = "cpolar_authtoken"
# 本地数据加密密钥（账号 Cookie JSON / last_login 列表的 Fernet 数据密钥）
KEY_COOKIE_STORE_DATA = "cookie_store_data_key"
COOKIE_PREFIX = "cookie_"


def ai_preset_key_name(preset_id: str) -> str:
    """返回快捷预设对应的密钥库键名。"""
    return f"{AI_PRESET_KEY_PREFIX}{preset_id}"


def is_available() -> bool:
    """检查 keyring 在当前系统是否可用（含运行时降级状态）"""
    return KEYRING_AVAILABLE and not _RUNTIME_BROKEN


def set_secret(key: str, value: str) -> None:
    """存储一个密钥到 keyring"""
    global _RUNTIME_BROKEN
    # keyring import 失败 或 运行时已确认后端不可用，直接走 fallback
    if not KEYRING_AVAILABLE or _RUNTIME_BROKEN:
        _fallback_set(key, value)
        return
    try:
        keyring.set_password(SERVICE_NAME, key, value)
        logger.debug(f"已加密存储 {key}")
    except NoKeyringError:
        # 无后端是稳定的运行时事实，永久降级，避免后续重复抛错
        _RUNTIME_BROKEN = True
        logger.warning(
            f"keyring 后端不可用，永久切换到 fallback 模式（key={key}）。"
            "可能原因：Credential Locker 服务未启动 / 受限会话 / 未安装推荐后端。"
        )
        _fallback_set(key, value)
    except Exception:
        # 其他瞬时异常（如单次凭证损坏）不永久降级，下次仍尝试 keyring
        logger.warning(f"keyring 存储失败 {key}，临时回退到 fallback", exc_info=True)
        _fallback_set(key, value)


def get_secret(key: str) -> str | None:
    """读取密钥"""
    global _RUNTIME_BROKEN
    if not KEYRING_AVAILABLE or _RUNTIME_BROKEN:
        return _fallback_get(key)
    try:
        return keyring.get_password(SERVICE_NAME, key)
    except NoKeyringError:
        _RUNTIME_BROKEN = True
        logger.warning(
            f"keyring 后端不可用，永久切换到 fallback 模式（key={key}）。"
            "可能原因：Credential Locker 服务未启动 / 受限会话 / 未安装推荐后端。"
        )
        return _fallback_get(key)
    except Exception:
        logger.warning(f"keyring 读取失败 {key}，临时回退到 fallback", exc_info=True)
        return _fallback_get(key)


def delete_secret(key: str) -> None:
    """删除一个密钥"""
    global _RUNTIME_BROKEN
    if not KEYRING_AVAILABLE or _RUNTIME_BROKEN:
        _fallback_delete(key)
        return
    try:
        keyring.delete_password(SERVICE_NAME, key)
    except NoKeyringError:
        _RUNTIME_BROKEN = True
        logger.warning(
            f"keyring 后端不可用，永久切换到 fallback 模式（key={key}）。"
            "可能原因：Credential Locker 服务未启动 / 受限会话 / 未安装推荐后端。"
        )
        _fallback_delete(key)
    except Exception:
        # 删除失败静默处理（原逻辑也是 pass）
        _fallback_delete(key)


def list_keys() -> list[str]:
    """列出所有已存密钥（仅名字）"""
    # 走 get_secret 统一入口：内部会自动处理运行时降级，避免重复抛 NoKeyringError
    if KEYRING_AVAILABLE and not _RUNTIME_BROKEN:
        try:
            # keyring 没有 list 接口，遍历预定义键
            keys = [
                KEY_SERVERCHAN, KEY_PUSHPLUS, KEY_BARK_SERVER, KEY_BARK_KEY,
                KEY_TELEGRAM_TOKEN, KEY_TELEGRAM_CHAT,
                KEY_WECOM_WEBHOOK, KEY_DINGTALK_WEBHOOK, KEY_DINGTALK_SECRET,
                KEY_WEBHOOK_URL, KEY_WEBHOOK_TOKEN,
                KEY_NTFY_SERVER, KEY_NTFY_TOPIC, KEY_NTFY_TOKEN,
                KEY_OPENAI_API_KEY, KEY_EMBEDDING_API_KEY,
                KEY_CPOLAR_AUTHTOKEN, KEY_COOKIE_STORE_DATA,
            ]
            return [k for k in keys if get_secret(k) is not None]
        except Exception:
            return []
    return list(_fallback_all().keys())


# ============== .env 迁移助手 ==============

def migrate_from_env(env_path: str = ".env") -> int:
    """从 .env 文件读取敏感 Key 并迁移到 keyring，成功后从 .env 删除

    Returns: 迁移的 Key 数量
    """
    env_file = Path(env_path)
    if not env_file.exists():
        return 0
    count = 0
    mapping = {
        "SERVERCHAN_KEY": KEY_SERVERCHAN,
        "PUSHPLUS_TOKEN": KEY_PUSHPLUS,
        "BARK_KEY": KEY_BARK_KEY,
        "OPENAI_API_KEY": KEY_OPENAI_API_KEY,
        "EMBEDDING_API_KEY": KEY_EMBEDDING_API_KEY,
    }
    new_lines = []
    for line in env_file.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            new_lines.append(line)
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key in mapping and value:
            set_secret(mapping[key], value)
            count += 1
            # 替换为占位符（保留结构）
            new_lines.append(f"{key}=__MIGRATED_TO_KEYRING__")
            logger.info(f"已迁移 {key} → keyring")
        else:
            new_lines.append(line)
    env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return count


# ============== 回退实现（keyring 不可用时） ==============

_FALLBACK_FILE = Path("data/.secrets.json")
_FALLBACK_WARNED = False
_DPAPI_PREFIX = "dpapi:"
_B64_PREFIX = "b64:"


class _DataBlob(ctypes.Structure):
    """Windows DPAPI 的 DATA_BLOB 结构（仅字段布局，无业务语义）"""
    _fields_ = [
        ("cbData", ctypes.c_ulong),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(plaintext: str) -> bytes | None:
    """用当前 Windows 用户的 DPAPI 加密文本（keyring 不可用时的强回退）

    返回 None 表示当前系统不是 Windows 或 DPAPI 调用失败；调用方应继续降级为
    base64（并保留原有一次性警告），不能把失败伪装成加密成功。
    """
    if os.name != "nt":
        return None
    try:
        dll = ctypes.WinDLL("crypt32.dll", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        raw = plaintext.encode("utf-8")
        blob_in = _DataBlob(
            len(raw), ctypes.cast(ctypes.create_string_buffer(raw, len(raw)),
                                  ctypes.POINTER(ctypes.c_char))
        )
        blob_out = _DataBlob()
        if not dll.CryptProtectData(
            ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
        ):
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def dpapi_unprotect(encrypted: bytes) -> bytes | None:
    """用 Windows DPAPI 解密字节串；非 Windows / 失败时返回 None"""
    if os.name != "nt" or not encrypted:
        return None
    try:
        dll = ctypes.WinDLL("crypt32.dll", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        blob_in = _DataBlob(
            len(encrypted), ctypes.cast(
                ctypes.create_string_buffer(encrypted, len(encrypted)),
                ctypes.POINTER(ctypes.c_char))
        )
        blob_out = _DataBlob()
        if not dll.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)
        ):
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def _warn_fallback() -> None:
    """首次使用 fallback 时打印一次性警告"""
    global _FALLBACK_WARNED
    if not _FALLBACK_WARNED:
        _FALLBACK_WARNED = True
        logger.warning(
            "⚠ keyring 不可用，敏感值改走本地回退存储 "
            f"{_FALLBACK_FILE}（Windows 优先 DPAPI，非 Windows 仅 base64）。"
            "建议安装 keyring 后运行 migrate_from_env() 迁移到系统密钥库。"
        )


def _obfuscate(value: str) -> str:
    """回退存储编码：Windows 用 DPAPI，其他平台用 base64（弱保护）

    为什么不把 base64 当加密：base64 只防肉眼误看，不防有意读取。Windows
    是产品主目标，keyring 不可用时仍可用当前用户 DPAPI 做真实加密；仅当
    DPAPI 也不可用（非 Windows/受限 ctypes）才退回 base64，并保留警告。
    """
    protected = _dpapi_protect(value)
    if protected is not None:
        return _DPAPI_PREFIX + base64.b64encode(protected).decode("ascii")
    return _B64_PREFIX + base64.b64encode(value.encode("utf-8")).decode("ascii")


def _deobfuscate(value: str) -> str:
    """解码回退存储；兼容历史无前缀的纯 base64 值与新版前缀格式"""
    if value.startswith(_DPAPI_PREFIX):
        protected = base64.b64decode(value[len(_DPAPI_PREFIX):])
        plain = dpapi_unprotect(protected)
        if plain is None:
            raise ValueError("DPAPI 解保护失败")
        return plain.decode("utf-8")
    if value.startswith(_B64_PREFIX):
        value = value[len(_B64_PREFIX):]
    return base64.b64decode(value.encode("ascii")).decode("utf-8")


def _set_file_permissions(path: Path) -> None:
    """限制文件权限为仅当前用户可读写（Unix: 600, Windows: best-effort）"""
    try:
        if os.name != "nt":
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def _fallback_set(key: str, value: str) -> None:
    _warn_fallback()
    _FALLBACK_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = _fallback_all()
    data[key] = _obfuscate(value)
    _FALLBACK_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _set_file_permissions(_FALLBACK_FILE)


def _fallback_get(key: str) -> str | None:
    raw = _fallback_all().get(key)
    if raw is None:
        return None
    try:
        return _deobfuscate(raw)
    except Exception:
        # 兼容旧版明文存储的值
        return raw


def _fallback_delete(key: str) -> None:
    data = _fallback_all()
    if key in data:
        del data[key]
        _FALLBACK_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )


def _fallback_all() -> dict[str, str]:
    if not _FALLBACK_FILE.exists():
        return {}
    try:
        return json.loads(_FALLBACK_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
