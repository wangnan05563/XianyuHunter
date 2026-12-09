"""行动中心动作卡与审计 API 合同测试（FR-23）

只拉起 FastAPI app 验证 HTTP 合同；实际审批/任务执行的服务层分支由
test_action_cards.py 覆盖，避免 API 测试依赖浏览器/调度器。
"""
from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import ItemRow, OpportunityActionRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-action-cards"
_NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "action-cards-api.db"))
        yield repo
        repo.engine.dispose()


@pytest.fixture
def client(tmp_repo: Repository, monkeypatch) -> TestClient:
    test_settings = Settings(web_token=_TEST_TOKEN)
    monkeypatch.setattr("xianyu_hunter.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", lambda: test_settings, raising=False)

    app.dependency_overrides[get_container] = lambda: SimpleNamespace(repo=tmp_repo)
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
    repo.add_notification(
        level="warn", category="price", title="ThinkPad X1 降价了",
        message="从 ¥5,800 降到 ¥5,200", link=None,
        dedup_key="price_drop:item-1:5200", user_id="default",
    )


def test_inbox_actions_contract_and_view_audit(client: TestClient, tmp_repo: Repository) -> None:
    _seed(tmp_repo)
    body = client.get("/api/v3/inbox", headers=_headers()).json()
    approval = next(item for item in body["items"] if item["type"] == "approval")
    assert approval["actions"]
    assert {a["action"] for a in approval["actions"]} >= {"approve", "dry_run", "view"}

    price = next(item for item in body["items"] if item["type"] == "price")
    assert {a["action"] for a in price["actions"]} == {"adjust_alert", "view"}

    r_view = client.post(
        f"/api/v3/inbox/{price['id']}/act",
        json={"action": "view", "confirm": False, "request_id": "api-view-1"},
        headers=_headers(),
    )
    assert r_view.status_code == 200
    view = r_view.json()
    assert view["ok"] is True
    assert view["status"] == "success"
    assert view["result"]["deep_link"] == "/items?focus=item-1"

    r_audit = client.get(f"/api/v3/audit/{view['trace_id']}", headers=_headers())
    assert r_audit.status_code == 200
    assert r_audit.json()["redacted"] is True
    assert r_audit.json()["action"] == "view"


def test_dangerous_action_needs_second_confirmation(client: TestClient, tmp_repo: Repository) -> None:
    _seed(tmp_repo)
    approval_id = next(
        item["id"] for item in client.get("/api/v3/inbox", headers=_headers()).json()["items"]
        if item["type"] == "approval"
    )

    pre = client.post(
        f"/api/v3/inbox/{approval_id}/act",
        json={"action": "approve", "confirm": False, "request_id": "api-approve-1"},
        headers=_headers(),
    )
    assert pre.status_code == 200
    payload = pre.json()
    assert payload["status"] == "confirmation_required"
    assert payload["confirmation_token"]

    no_token = client.post(
        f"/api/v3/inbox/{approval_id}/act",
        json={"action": "approve", "confirm": True, "request_id": "api-approve-1"},
        headers=_headers(),
    )
    assert no_token.status_code == 400

    bad_action = client.post(
        f"/api/v3/inbox/{approval_id}/act",
        json={"action": "resume", "confirm": True},
        headers=_headers(),
    )
    assert bad_action.status_code == 422

    missing = client.post(
        "/api/v3/inbox/not-found/act",
        json={"action": "view", "confirm": True},
        headers=_headers(),
    )
    assert missing.status_code == 404

    missing_audit = client.get("/api/v3/audit/not-found", headers=_headers())
    assert missing_audit.status_code == 404
