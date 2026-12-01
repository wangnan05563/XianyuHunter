"""FR-15 账号矩阵健康与状态展示（T06792）

覆盖：
1. 七要素齐全（在线状态/健康分/Cookie 年龄/最近成功/绑定任务/代理/风险标签）；
2. 健康分四维权重与可展开原因（reasons 每维 score/max/detail）；
3. 用户隔离：A 异常不污染 B 行（账号切换不污染其他账号状态）；
4. Cookie 年龄/过期/老化派生；绑定任务按 user_id 圈定；代理池全局摘要；
5. GET /api/auth/accounts/matrix 端点鉴权 + is_current 标记。
"""
from __future__ import annotations

import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, text as sa_text, update

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import (
    ProxyRow, UserCookieRow, UserRow, _utcnow,
)
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules import account_matrix
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-fr15"


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "test.db"))
        yield repo
        repo.engine.dispose()


def _seed_user(repo, user_id, *, status="active", nickname="", alias="",
               last_active=None, last_login=None):
    with repo.engine.begin() as conn:
        conn.execute(insert(UserRow).values(
            user_id=user_id, nickname=nickname or user_id, custom_alias=alias,
            status=status,
            last_active_at=last_active or _utcnow(),
            last_login_at=last_login or _utcnow(),
        ))


def _seed_cookie(repo, user_id, *, name="unb", expires=-1, updated_at=None):
    with repo.engine.begin() as conn:
        conn.execute(insert(UserCookieRow).values(
            user_id=user_id, host_key=".goofish.com", name=name, value="v",
            expires=expires,
            created_at=updated_at or _utcnow(),
            updated_at=updated_at or _utcnow(),
        ))


def _seed_task(repo, task_id, user_id, *, status="running"):
    repo.upsert_task({
        "id": task_id, "name": f"任务-{task_id}", "keyword": "k", "max_price": 100.0,
        "cron": "*/5 * * * *", "use_cron": 0, "interval_seconds": 60.0,
        "mode": "notify", "status": status, "user_id": user_id,
    })


def _seed_event(repo, user_id, etype, *, level="info", created_at=None):
    repo.save_event({
        "type": etype, "stage": "misc", "level": level, "user_id": user_id,
        "message": etype,
    })
    if created_at is not None:
        from xianyu_hunter.infra.db_models import EventRow
        with repo.engine.begin() as conn:
            conn.execute(
                update(EventRow)
                .where(EventRow.user_id == user_id, EventRow.type == etype)
                .values(created_at=created_at)
            )


def _matrix(repo, current="u1"):
    users = [
        {"user_id": r[0], "nickname": r[1], "custom_alias": r[2],
         "status": r[3], "last_active_at": r[4], "last_login_at": r[5]}
        for r in repo.engine.connect().execute(sa_text(
            "SELECT user_id, nickname, custom_alias, status, last_active_at, last_login_at "
            "FROM users"
        )).fetchall()
    ]
    return account_matrix.build_matrix(repo.engine, users, current_user_id=current)


def test_matrix_seven_elements_healthy_account(tmp_repo):
    _seed_user(tmp_repo, "u1", nickname="主号", alias="主力")
    _seed_cookie(tmp_repo, "u1")
    _seed_task(tmp_repo, "t1", "u1")
    _seed_event(tmp_repo, "u1", "buy.succeeded")
    with tmp_repo.engine.begin() as conn:
        conn.execute(insert(ProxyRow).values(url="http://p1:8080", status="active"))
    m = _matrix(tmp_repo)
    row = m["accounts"][0]
    assert row["online"] is True and row["is_current"] is True
    assert row["status"] == "active"
    assert row["cookie"]["count"] == 1 and row["cookie"]["age_days"] < 1
    assert row["last_success_at"] is not None
    assert row["bound_tasks"] == [{"id": "t1", "name": "任务-t1", "status": "running"}]
    assert row["proxy"] == {"total": 1, "active": 1, "disabled": 0,
                            "note": "全局轮换池，账号级无独占绑定"}
    assert row["risk_tags"] == []
    assert row["health"]["score"] == 100
    assert [r["key"] for r in row["health"]["reasons"]] == ["state", "cookie", "freshness", "risk"]
    assert m["summary"] == {"total": 1, "online": 1, "expired": 0, "disabled": 0, "runnable": 1}


def test_account_state_isolation_between_users(tmp_repo):
    """A 登录过期 + B 正常：B 的矩阵行与分数完全不受 A 影响"""
    _seed_user(tmp_repo, "uA", status="expired")
    _seed_user(tmp_repo, "uB", status="active")
    _seed_cookie(tmp_repo, "uB")
    _seed_task(tmp_repo, "tB", "uB")
    _seed_event(tmp_repo, "uB", "task.search_done")
    m = _matrix(tmp_repo, current="uB")
    rows = {r["user_id"]: r for r in m["accounts"]}
    a, b = rows["uA"], rows["uB"]
    assert a["online"] is False and "登录过期" in a["risk_tags"]
    assert a["health"]["score"] < b["health"]["score"]
    assert b["health"]["score"] == 100  # B 全维度健康，不受 A 状态影响
    # B 的 bound_tasks 不含 A 的任务；A 的 user_cookies 为空
    assert [t["id"] for t in b["bound_tasks"]] == ["tB"]
    assert a["cookie"]["count"] == 0 and "无登录态Cookie" in a["risk_tags"]


def test_cookie_age_stale_and_expired(tmp_repo):
    old = _utcnow() - timedelta(days=40)
    _seed_user(tmp_repo, "u1")
    _seed_cookie(tmp_repo, "u1", updated_at=old)
    _seed_cookie(tmp_repo, "u1", name="_m_h5_tk", expires=1_000, updated_at=old)
    m = _matrix(tmp_repo)
    row = m["accounts"][0]
    assert row["cookie"]["age_days"] > 30
    assert row["cookie"]["expired_count"] == 1
    assert "Cookie已过期" in row["risk_tags"] and "Cookie老化" in row["risk_tags"]
    stale = next(r for r in row["health"]["reasons"] if r["key"] == "cookie")
    assert stale["score"] < account_matrix.WEIGHTS["cookie"]


def test_last_success_window_and_no_success_tag(tmp_repo):
    _seed_user(tmp_repo, "u1")
    _seed_cookie(tmp_repo, "u1")
    _seed_event(tmp_repo, "u1", "eval.passed",
                created_at=_utcnow() - timedelta(days=10))
    _seed_event(tmp_repo, "u1", "task.error", level="error")
    m = _matrix(tmp_repo)
    row = m["accounts"][0]
    # error 级事件不算成功；10 天前的成功 → 观察窗内无成功
    assert row["last_success_at"] is not None
    assert f"{account_matrix._NO_SUCCESS_WINDOW_DAYS}天无成功记录" in row["risk_tags"]
    fresh = next(r for r in row["health"]["reasons"] if r["key"] == "freshness")
    assert fresh["score"] == 7  # 7<10<=30 档


def test_proxy_pool_down_tags_all_rows(tmp_repo):
    _seed_user(tmp_repo, "u1")
    _seed_user(tmp_repo, "u2")
    _seed_cookie(tmp_repo, "u1")
    _seed_cookie(tmp_repo, "u2")
    _seed_event(tmp_repo, "u1", "buy.succeeded")
    _seed_event(tmp_repo, "u2", "buy.succeeded")
    with tmp_repo.engine.begin() as conn:
        conn.execute(insert(ProxyRow).values(url="http://p1:8080", status="disabled"))
    m = _matrix(tmp_repo)
    assert all("代理池不可用" in r["risk_tags"] for r in m["accounts"])


def test_recent_risk_events_add_tags(tmp_repo):
    _seed_user(tmp_repo, "u1")
    _seed_cookie(tmp_repo, "u1")
    _seed_event(tmp_repo, "u1", "buy.succeeded")
    _seed_event(tmp_repo, "u1", "waf.blocked", level="error")
    row = _matrix(tmp_repo)["accounts"][0]
    assert "近期风控拦截" in row["risk_tags"]
    assert row["health"]["score"] == 100 - account_matrix.RISK_TAG_PENALTY


def test_disabled_account_zero_state_score(tmp_repo):
    _seed_user(tmp_repo, "u1", status="disabled")
    _seed_cookie(tmp_repo, "u1")
    _seed_event(tmp_repo, "u1", "buy.succeeded")
    row = _matrix(tmp_repo)["accounts"][0]
    assert row["status"] == "disabled" and "已禁用" in row["risk_tags"]
    state = next(r for r in row["health"]["reasons"] if r["key"] == "state")
    assert state["score"] == 0


def test_empty_users_matrix(tmp_repo):
    m = _matrix(tmp_repo)
    assert m["accounts"] == []
    assert m["summary"]["total"] == 0 and m["summary"]["runnable"] == 0


# ---------------------------------------------------------------------------
# 端点层
# ---------------------------------------------------------------------------

@pytest.fixture
def client(tmp_repo, monkeypatch):
    test_settings = Settings(web_token=_TEST_TOKEN)
    monkeypatch.setattr("xianyu_hunter.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", lambda: test_settings, raising=False)

    class _FakeContainer:
        def __init__(self, repo):
            self.repo = repo

    app.dependency_overrides[get_container] = lambda: _FakeContainer(tmp_repo)

    from xianyu_hunter.web.services.user_manager import UserManager

    um = UserManager(tmp_repo.engine)
    monkeypatch.setattr("xianyu_hunter.web.routes.api_accounts.get_user_manager", lambda: um)
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _headers():
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


def test_matrix_endpoint_returns_rows_with_current_flag(tmp_repo, client):
    _seed_user(tmp_repo, "u1")
    _seed_user(tmp_repo, "u2")
    resp = client.get("/api/auth/accounts/matrix", headers=_headers())
    assert resp.status_code == 200, resp.text
    data = resp.json()
    rows = {r["user_id"]: r for r in data["accounts"]}
    assert set(rows) == {"u1", "u2"}
    # 端点默认当前用户为 default（无 cookie 会话时 request.state 未注入 → default）
    assert all(r["is_current"] is False for r in rows.values())
    assert data["summary"]["total"] == 2
