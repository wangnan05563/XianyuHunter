"""隧道凭据读写（cpolar authtoken 统一走 secrets 通道）

历史配置把 token 明文写在 config.yaml；新口径优先读 secrets，读不到时
兼容旧 YAML 取值，保存时只写 secrets、不再回写 YAML。
"""
from __future__ import annotations

from xianyu_hunter.infra import secrets
from xianyu_hunter.infra.yaml_config import get_config


def get_cpolar_authtoken() -> str:
    """读取 cpolar token：secrets 优先，旧 YAML 明文兜底"""
    token = secrets.get_secret(secrets.KEY_CPOLAR_AUTHTOKEN) or ""
    if token:
        return token
    return get_config().tunnel.cpolar_authtoken or ""


def save_cpolar_authtoken(token: str) -> bool:
    """把 token 写入 secrets；空值不写入"""
    if not token:
        return False
    secrets.set_secret(secrets.KEY_CPOLAR_AUTHTOKEN, token)
    return True
