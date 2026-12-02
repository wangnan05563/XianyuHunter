"""Chromium v10 Cookie 加密列回归

覆盖：
- AES-256-GCM v10 往返
- v20 不误判为可解密
- 有主密钥时 cookie_db 写 encrypted_value、value 留空
- 无主密钥时保持明文
- Local State 主密钥解析（DPAPI 解密经 monkeypatch）
"""
from __future__ import annotations

import base64
import json
import sqlite3

from xianyu_hunter.infra import secrets
from xianyu_hunter.web.services import chrome_cookie_crypt
from xianyu_hunter.web.services.cookie_db import init_cookie_table, upsert_cookie


def _key() -> bytes:
    return b"k" * 32


def test_v10_roundtrip():
    blob = chrome_cookie_crypt.encrypt_value(_key(), "2209384756290")
    assert blob is not None
    assert blob[:3] == b"v10"
    assert chrome_cookie_crypt.decrypt_value(_key(), blob) == "2209384756290"


def test_v20_not_decrypted():
    assert chrome_cookie_crypt.decrypt_value(_key(), b"v20abcdef") is None


def _cookie() -> dict:
    return {
        "host_key": ".goofish.com",
        "name": "unb",
        "value": "2209384756290",
        "path": "/",
        "expires_utc": 1,
        "is_secure": 1,
        "is_httponly": 1,
        "creation_utc": 1,
        "last_access_utc": 1,
    }


def test_cookie_db_writes_encrypted_value_when_key_available():
    conn = sqlite3.connect(":memory:")
    init_cookie_table(conn)

    upsert_cookie(conn, _cookie(), aes_key=_key())

    value, enc = conn.execute("SELECT value, encrypted_value FROM cookies").fetchone()
    assert value == ""
    assert bytes(enc)[:3] == b"v10"
    assert chrome_cookie_crypt.decrypt_value(_key(), bytes(enc)) == "2209384756290"


def test_cookie_db_keeps_plaintext_without_key():
    conn = sqlite3.connect(":memory:")
    init_cookie_table(conn)

    upsert_cookie(conn, _cookie())

    value, enc = conn.execute("SELECT value, encrypted_value FROM cookies").fetchone()
    assert value == "2209384756290"
    assert bytes(enc) == b""


def test_load_master_key_from_local_state(tmp_path, monkeypatch):
    user_data = tmp_path / "User Data"
    (user_data / "Default" / "Network").mkdir(parents=True)
    local_state = user_data / "Local State"
    local_state.write_text(
        json.dumps({"os_crypt": {"encrypted_key": base64.b64encode(b"DPAPI" + b"wrapped").decode()}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(secrets, "dpapi_unprotect", lambda _blob: _key())

    assert chrome_cookie_crypt.load_master_key(user_data) == _key()
    assert chrome_cookie_crypt.master_key_for_cookie_db(
        user_data / "Default" / "Network" / "Cookies") == _key()
