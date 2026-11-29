"""FR-24 摘要 API 合同测试：预览接口 + 摘要通知进入行动中心"""
from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from xianyu_hunter.config import Settings
from xianyu_hunter.domain.events import Event, EventType
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.infra.yaml_config import QuietHoursConfig
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.services.notification_digest import NotificationDigestService

_TEST_TOKEN = "test-token-digest"
_AT = datetime(2026, 11, 29, 23, 45, tzinfo=timezone.utc)
_AFTER = datetime(2026, 11, 30, 7, 30, tzinfo=timezone.utc)


@pytest.fixture
def repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        item = Repository(str(Path(d) / "digest-api.db"))
        yield item
        item.engine.dispose()


@pytest.fixture
def service(repo: Repository) -> NotificationDigestService:
    cfg = QuietHoursConfig(enabled=True, start="22:00", end="07:00")
    return NotificationDigestService(repo, config_provider=lambda: cfg)


@pytest.fixture
def client(repo: Repository, service: NotificationDigestService, monkeypatch) -> TestClient:
    test_settings = Settings(web_token=_TEST_TOKEN)
    monkeypatch.setattr("xianyu_hunter.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", lambda: test_settings, raising=False)
    app.dependency_overrides[get_container] = lambda: SimpleNamespace(
        repo=repo, digest_service=service,
    )
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


def _seed(service: NotificationDigestService) -> None:
    service.record_suppressed(
        Event(
            type=EventType.PRICE_DROPPED,
            item_id="item-1",
            payload={"item_title": "ThinkPad X1", "new_price": 5200},
            user_id="default",
        ),
        now=_AT,
    )


def test_digest_preview_contract(client: TestClient, service: NotificationDigestService) -> None:
    _seed(service)
    body = client.get("/api/notifier/digest", headers=_headers()).json()
    assert body["enabled"] is True
    assert body["pending_count"] == 1
    assert body["items"][0]["deep_link"] == "/items?focus=item-1"
    assert "payload_json" not in body["items"][0]


def test_digest_summary_enters_action_inbox(
    client: TestClient, repo: Repository, service: NotificationDigestService
) -> None:
    _seed(service)
    service.flush_due("default", now=_AFTER)

    body = client.get("/api/v3/inbox", headers=_headers()).json()
    digest = next(item for item in body["items"] if item["title"].startswith("通知摘要"))
    assert digest["priority"] == "digest"
    assert digest["type"] == "weekly"
    assert digest["deep_link"] == "/inbox?priority=digest"
    assert any(action["action"] == "view" for action in digest["actions"])
