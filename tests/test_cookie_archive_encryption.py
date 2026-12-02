"""Cookie 档案整文件加密（xh-secret-box-v1）回归

覆盖：
- 写入即密文，磁盘不出现 Cookie 明文
- 旧明文档案首次读取自动迁移为密文
- 密文损坏时 fail-closed 返回 None，不把信封当数据
- list / dict 两种 payload 均可用
"""
from __future__ import annotations

import json

from xianyu_hunter.infra import secret_box
from xianyu_hunter.web.services.cookie_store import load_cookie_payload, write_cookie_payload


def _payload() -> dict:
    return {
        "exported_at": 1700000000.0,
        "method": "test",
        "cookie_count": 2,
        "cookies": [
            {"name": "unb", "value": "2209384756290", "domain": ".goofish.com", "path": "/"},
            {"name": "cookie2", "value": "c8421f9e5b6d7a3b9c0e1f2d3a4b5c6d", "domain": ".goofish.com", "path": "/"},
        ],
    }


def test_write_encrypts_and_load_roundtrip(tmp_path):
    path = tmp_path / "cookies_default.json"

    assert write_cookie_payload(path, _payload()) is True

    text = path.read_text(encoding="utf-8")
    envelope = json.loads(text)
    assert envelope["format"] == "xh-secret-box-v1"
    assert envelope["alg"] == "fernet"
    assert "2209384756290" not in text
    assert "c8421f9e5b6d7a3b9c0e1f2d3a4b5c6d" not in text

    assert load_cookie_payload(path) == _payload()


def test_load_legacy_plaintext_migrates_in_place(tmp_path):
    path = tmp_path / "cookies_legacy.json"
    path.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")

    assert load_cookie_payload(path) == _payload()
    migrated = json.loads(path.read_text(encoding="utf-8"))
    assert migrated["format"] == "xh-secret-box-v1"
    assert "2209384756290" not in path.read_text(encoding="utf-8")


def test_tampered_envelope_returns_none(tmp_path):
    path = tmp_path / "cookies_tampered.json"
    sealed = secret_box.encrypt_payload(_payload())
    sealed["data"] = sealed["data"][:-4] + "AAAA"
    path.write_text(json.dumps(sealed), encoding="utf-8")

    assert load_cookie_payload(path) is None


def test_list_payload_roundtrip(tmp_path):
    path = tmp_path / "last_login_cookies.json"
    cookies = [{"name": "unb", "value": "2209384756290", "domain": ".goofish.com", "path": "/"}]

    assert write_cookie_payload(path, cookies) is True
    assert load_cookie_payload(path) == cookies
