"""行动中心统一收件箱 API 合同测试（FR-22）

与 test_action_inbox.py 分开：API 测试必须拉起完整 FastAPI app（含 chatbot 子容器），
单独成文件可让服务层测试不再背上整个应用的导入成本。
"""
from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import ItemRow, OpportunityActionRow, OrderRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.services.action_inbox import INBOX_TYPE_VALUES

_TEST_TOKEN = "test-token-inbox"
_NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "inbox-api.db"))
        yield repo
        repo.engine.dispose()


@pytest.fixture
def client(tmp_repo: Repository, monkeypatch) -> TestClient:
    test_settings = Settings(web_token=_TEST_TOKEN)

    def _fake_settings():
        return test_settings

    monkeypatch.setattr("xianyu_hunter.config.get_settings", _fake_settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", _fake_settings, raising=False)

    class _FakeContainer:
        def __init__(self, repo):
            self.repo = repo

    fake = _FakeContainer(tmp_repo)
    app.dependency_overrides[get_container] = lambda: fake
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


def _seed(repo: Repository) -> None:
    with repo.engine.begin() as conn:
        conn.execute(insert(ItemRow).values(
            id="item-1", title="ThinkPad X1 Carbon 2021", price=5200.0, user_id="default",
            first_seen=_NOW.replace(tzinfo=None), last_seen=_NOW.replace(tzinfo=None),
        ))
        conn.execute(insert(OpportunityActionRow).values(
            id="action-1", batch_id="batch-1", user_id="default", item_id="item-1",
            action="approve", status="applied", created_at=_NOW.replace(tzinfo=None),
        ))
        conn.execute(insert(OrderRow).values(
            id="order-1", item_id="item-1", order_no="NO-1", price=5200.0,
            status="dry_run", type="dry_run", user_id="default",
            # 执行卡只投影最近 7 天的订单，接口不接收 now，种子必须跟随真实当前时间
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        ))
    repo.add_notification(
        level="warn", category="price", title="ThinkPad X1 降价了",
        message="从 ¥5,800 降到 ¥5,200，已落入你的目标区间。",
        link=None, dedup_key="price_drop:item-1:5200", user_id="default",
    )
    repo.add_notification(
        level="err", category="auth", title="闲鱼登录态已过期",
        message="账号 A 的登录态已过期，抢单会失败。",
        link="/accounts", dedup_key="auth_down:account-a", user_id="default",
    )


def test_api_contract_and_filters(client: TestClient, tmp_repo: Repository) -> None:
    _seed(tmp_repo)

    r = client.get("/api/v3/inbox", headers=_headers())
    assert r.status_code == 200
    body = r.json()
    assert body["total"] >= 4
    assert body["groups"]
    assert {item["type"] for item in body["items"]} == set(INBOX_TYPE_VALUES)
    assert body["types"]

    r_filtered = client.get("/api/v3/inbox?type=price,account", headers=_headers())
    assert r_filtered.status_code == 200
    assert {item["type"] for item in r_filtered.json()["items"]} <= {"price", "account"}

    r_bad = client.get("/api/v3/inbox?type=unknown", headers=_headers())
    assert r_bad.status_code == 400

    r_bad_read = client.get("/api/v3/inbox?read=bogus", headers=_headers())
    assert r_bad_read.status_code == 400

    item_id = body["items"][0]["id"]
    r_one = client.post(f"/api/v3/inbox/{item_id}/read", headers=_headers())
    assert r_one.status_code == 200
    assert r_one.json()["ok"] is True

    r_batch = client.post("/api/v3/inbox/read", json={"ids": [item_id]}, headers=_headers())
    assert r_batch.status_code == 200

    r_all = client.post("/api/v3/inbox/read_all", headers=_headers())
    assert r_all.status_code == 200
    assert r_all.json()["updated"] >= 0
    assert client.get("/api/v3/inbox", headers=_headers()).json()["counts"]["unread"] == 0
