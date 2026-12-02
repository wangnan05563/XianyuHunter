"""cpolar authtoken 走 secrets 通道回归

覆盖：
- save/get 优先 secrets
- 配置保存时 token 只落 secrets，YAML 不再出现明文
- 启动前迁移：secrets 已有 token 时删除 YAML 历史明文键
"""
from __future__ import annotations

import yaml

from xianyu_hunter.infra import secrets
from xianyu_hunter.web.routes import api_tunnel
from xianyu_hunter.web.routes.api_tunnel import TunnelConfigBody, tunnel_config_save
from xianyu_hunter.web.services import tunnel_credentials


def test_save_and_get_uses_secrets():
    assert tunnel_credentials.save_cpolar_authtoken("tok-1234") is True
    assert tunnel_credentials.get_cpolar_authtoken() == "tok-1234"
    assert secrets.get_secret(secrets.KEY_CPOLAR_AUTHTOKEN) == "tok-1234"


def test_config_save_keeps_token_out_of_yaml(monkeypatch, tmp_path):
    target = tmp_path / "config.yaml"
    raw = {"tunnel": {"provider": "cpolar", "cpolar_authtoken": "legacy-token"}, "server": {"port": 8000}}
    monkeypatch.setattr(api_tunnel, "_load_yaml_raw", lambda: raw)
    monkeypatch.setattr(api_tunnel, "_config_yaml_path", lambda: target)
    monkeypatch.setattr(api_tunnel, "reload_config", lambda: None)
    monkeypatch.setattr(api_tunnel, "_tunnel_service", None)

    resp = tunnel_config_save(TunnelConfigBody(
        provider="cpolar", cpolar_authtoken="new-token-5678"))

    assert resp.status_code == 200
    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert "cpolar_authtoken" not in written["tunnel"]
    assert written["server"]["port"] == 8000
    assert secrets.get_secret(secrets.KEY_CPOLAR_AUTHTOKEN) == "new-token-5678"


def test_purge_legacy_token_removes_yaml_key(monkeypatch, tmp_path):
    target = tmp_path / "config.yaml"
    legacy = {"tunnel": {"provider": "cpolar", "cpolar_authtoken": "legacy-token"}}
    target.write_text(yaml.safe_dump(legacy), encoding="utf-8")
    monkeypatch.setattr(api_tunnel, "_load_yaml_raw", lambda: legacy)
    monkeypatch.setattr(api_tunnel, "_config_yaml_path", lambda: target)
    monkeypatch.setattr(api_tunnel, "reload_config", lambda: None)
    secrets.set_secret(secrets.KEY_CPOLAR_AUTHTOKEN, "legacy-token")

    api_tunnel._purge_legacy_cpolar_token()

    written = yaml.safe_load(target.read_text(encoding="utf-8"))
    assert "cpolar_authtoken" not in written["tunnel"]
