"""T06805 安全合规与越权测试（NFR-05 / NFR-06 / NFR-08）

验收口径：
- NFR-05：本地默认仅 127.0.0.1；敏感 header 日志脱敏；密钥哈希存储锚点。
- NFR-06：写接口归属校验既有测试群 + 本文件新增「审计不可篡改」面：
  db_admin 通用入口禁改/禁删审计表与自身审计留痕行（db_admin.* events）。
- NFR-08：采集域 QPS ≤1 内置规则；验证码默认不自动突破（无 auto_solver 接线）。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from xianyu_hunter.infra.db_models import EventRow
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.middleware.auth import PUBLIC_PREFIXES
from xianyu_hunter.web.middleware.error_capture import _sanitize_headers
from xianyu_hunter.web.routes.api_db_admin import ALLOWED_TABLES, router


# ============== NFR-05 ==============

def test_default_server_host_is_loopback():
    from xianyu_hunter.infra.yaml_config import ServerConfig
    cfg = ServerConfig()
    assert cfg.host == "127.0.0.1"


def test_error_capture_sanitizes_sensitive_headers():
    out = _sanitize_headers({
        "Authorization": "Bearer secret-token",
        "Cookie": "session=abc",
        "xh_token": "tok",
        "Content-Type": "application/json",
    })
    assert out["Authorization"] == "***"
    assert out["Cookie"] == "***"
    assert out["xh_token"] == "***"
    assert out["Content-Type"] == "application/json"


def test_pairing_tokens_stored_as_hash():
    """FR-33 密钥存储锚点：配对/设备令牌库内只存哈希，明文不落库。"""
    src = Path("backend/xianyu_hunter/web/services/pairing.py").read_text(encoding="utf-8")
    assert re.search(r"sha256|hexdigest", src)
    assert "token_hash" in src or "code_hash" in src


# ============== NFR-06 审计不可篡改 ==============

class _FakeRepo:
    def __init__(self, engine):
        self.engine = engine
        self.audits: list[dict] = []

    def save_event(self, ev: dict):
        self.audits.append(ev)


class _FakeContainer:
    def __init__(self, engine):
        self.repo = _FakeRepo(engine)


@pytest.fixture()
def client():
    from sqlalchemy.pool import StaticPool
    eng = create_engine("sqlite://", poolclass=StaticPool,
                        connect_args={"check_same_thread": False})
    EventRow.__table__.create(eng)
    with eng.begin() as conn:
        conn.execute(text(
            "INSERT INTO events (type, stage, level, message, user_id, created_at) "
            "VALUES ('db_admin.delete', 'db_admin', 'warning', '留痕', 'default', DATETIME('now'))"
        ))
        conn.execute(text(
            "INSERT INTO events (type, stage, level, message, user_id, created_at) "
            "VALUES ('task.stage', 'collector', 'info', '业务事件', 'default', DATETIME('now'))"
        ))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_container] = lambda: _FakeContainer(eng)
    return TestClient(app), eng


def test_audit_tables_outside_db_admin_whitelist(client, ):
    c, _ = client
    for t in ("action_audits", "chatbot_audit_logs"):
        assert t not in ALLOWED_TABLES
        r = c.patch(f"/api/db-admin/tables/{t}/rows/1", json={"values": {"x": 1}})
        assert r.status_code == 400  # 白名单是第一道闸


def test_db_admin_update_audit_event_row_403(client):
    c, _ = client
    r = c.patch("/api/db-admin/tables/events/rows/1",
                json={"values": {"message": "篡改"}})
    assert r.status_code == 403
    assert "db_admin.delete" in r.json()["detail"]


def test_db_admin_delete_audit_event_row_403(client):
    c, _ = client
    r = c.delete("/api/db-admin/tables/events/rows/1",
                 params={"confirm_token": "CONFIRM_DELETE"})
    assert r.status_code == 403


def test_db_admin_batch_delete_audit_event_403(client):
    c, _ = client
    r = c.post("/api/db-admin/tables/events/rows/batch-delete",
               json={"ids": [2, 1], "confirm_token": "CONFIRM_DELETE"})
    assert r.status_code == 403


def test_db_admin_business_event_row_still_editable(client):
    """防误伤：非 db_admin.* 留痕的业务事件行维护能力不变。"""
    c, _ = client
    r = c.patch("/api/db-admin/tables/events/rows/2",
                json={"values": {"message": "修正"}})
    assert r.status_code == 200, r.text


def test_public_whitelist_no_growth_anchor():
    """免认证面只收不放：白名单条目数冻结为当前审计值。

    T06890 收紧：/api/tunnel/start|stop、/api/notifier/、/api/auth/cookie 等写端点
    已从完全公开白名单移入 LOOPBACK_ONLY_WRITE_PREFIXES（仅本机回环免认证，
    远程经隧道来源强制认证）。任何新增完全公开条目必须经本断言失败暴露并人工评审。
    """
    from xianyu_hunter.web.middleware.auth import LOOPBACK_ONLY_WRITE_PREFIXES
    assert len(PUBLIC_PREFIXES) <= 26
    for tightened in LOOPBACK_ONLY_WRITE_PREFIXES:
        assert tightened not in PUBLIC_PREFIXES, f"写端点 {tightened} 不得回到完全公开白名单"


# ============== NFR-08 采集合规 ==============

def test_builtin_domain_rules_xianyu_qps_le_1():
    from xianyu_hunter.modules.domain_rate_limiter import BUILTIN_RULES
    assert BUILTIN_RULES["goofish.com"].qps <= 1.0
    assert BUILTIN_RULES["2.taobao.com"].qps <= 1.0


def test_default_domain_qps_le_1():
    from xianyu_hunter.modules.domain_rate_limiter import DEFAULT_QPS
    assert DEFAULT_QPS <= 1.0


def test_anti_detect_default_qps_le_1():
    from xianyu_hunter.modules.anti_detect import AntiDetectConfig
    assert AntiDetectConfig().qps <= 1


def test_collector_enforces_limiter_before_navigation():
    """采集导航前强制排队（DomainBusyError 不得静默吞）。"""
    src = Path("backend/xianyu_hunter/modules/collector/_base.py").read_text(encoding="utf-8")
    assert "get_default_limiter" in src
    assert "DomainBusyError" in src


def test_captcha_handler_has_no_auto_solver_by_default():
    from xianyu_hunter.modules.captcha_handler import CaptchaHandler
    assert CaptchaHandler()._auto_solver is None


def test_captcha_auto_solver_not_wired_in_production():
    """不绕过验证码：自动求解接线链在生产代码中不可达。

    - configure_captcha_handler(...) 全库零调用点（求解器无法注入）；
    - .set_auto_solver( 仅存在于 login_orchestrator 的可选接线方法体内，
      该方法无人调用 → 默认路径永远是「检测 + 人工」。
    若未来接入自动破解滑块，本测试红灯 → 必须过合规评审。
    """
    backend = Path("backend/xianyu_hunter")
    configure_calls: list[str] = []
    solver_files: set[str] = set()
    for py in backend.rglob("*.py"):
        if py.name == "captcha_handler.py":
            continue
        for i, ln in enumerate(py.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            s = ln.strip()
            if s.startswith("def ") or s.startswith("#"):
                continue
            if "configure_captcha_handler(" in s:
                configure_calls.append(f"{py.name}:{i}")
            if ".set_auto_solver(" in s:
                solver_files.add(py.name)
    assert configure_calls == []
    assert solver_files <= {"login_orchestrator.py"}

