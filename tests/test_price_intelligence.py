from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert

from xianyu_hunter.infra.db_models import PriceHistoryRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.price_intelligence import PriceIntelligenceService
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.routes.api_price_intelligence import router


@pytest.fixture
def repo(tmp_path):
    return Repository(db_path=str(tmp_path / "price-intelligence.db"))


def _seed_snapshots(repo, rows):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    values = [
        {
            "item_id": item_id,
            "price": price,
            "source": source,
            "user_id": user_id,
            "captured_at": now - timedelta(days=days_ago),
        }
        for item_id, price, source, user_id, days_ago in rows
    ]
    with repo.engine.begin() as conn:
        conn.execute(insert(PriceHistoryRow), values)


def test_service_returns_range_and_historical_lows_with_drops(repo):
    _seed_snapshots(repo, [
        ("i1", 50.0, "collect", "alice", 40),
        ("i1", 90.0, "live_search", "alice", 20),
        ("i1", 80.0, "detail", "alice", 1),
        ("i1", 1.0, "collect", "bob", 0),
    ])
    repo.upsert_task({
        "id": "t1", "name": "任务", "keyword": "关键词", "max_price": 75.0, "user_id": "alice",
    })

    result = PriceIntelligenceService(repo).build(
        "i1", days=30, user_id="alice", task=repo.get_task("t1", user_id="alice"),
    )

    assert result["price_type"] == "listing"
    assert result["price_type_label"] == "采集价（在售价）"
    assert result["sample_count"] == 2
    assert result["sufficient"] is True
    assert result["current_price"]["price"] == 80.0
    assert result["range_low"]["price"] == 80.0
    assert result["historical_low"]["price"] == 50.0
    assert result["psychological_price"] == 75.0
    assert result["psychological_price_source"] == "task.max_price"
    assert len(result["drops"]) == 1
    assert result["drops"][0]["previous_price"] == 90.0
    assert result["drops"][0]["price"] == 80.0
    assert result["drops"][0]["source"] == "detail"
    assert [p["source"] for p in result["points"]] == ["live_search", "detail"]


def test_service_marks_single_sample_as_insufficient(repo):
    _seed_snapshots(repo, [("i1", 100.0, "collect", "alice", 1)])

    result = PriceIntelligenceService(repo).build("i1", days=30, user_id="alice")

    assert result["sample_count"] == 1
    assert result["sufficient"] is False
    assert "样本不足" in result["insufficient_reason"]
    assert result["range_low"] is None
    assert result["historical_low"] is None
    assert result["drops"] == []
    assert result["current_price"]["price"] == 100.0


def test_service_returns_empty_degraded_state_without_history(repo):
    result = PriceIntelligenceService(repo).build("missing", days=90, user_id="alice")

    assert result["sample_count"] == 0
    assert result["sufficient"] is False
    assert result["points"] == []
    assert result["current_price"] is None
    assert result["range_low"] is None
    assert result["historical_low"] is None


def test_v3_route_validates_range_and_task_ownership(repo):
    _seed_snapshots(repo, [
        ("i1", 100.0, "collect", "default", 2),
        ("i1", 90.0, "detail", "default", 1),
    ])
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_container] = lambda: SimpleNamespace(repo=repo)
    client = TestClient(app)

    ok = client.get("/api/v3/price-intelligence/i1", params={"days": 7})
    assert ok.status_code == 200, ok.text
    assert ok.json()["sufficient"] is True
    assert ok.json()["days"] == 7

    invalid = client.get("/api/v3/price-intelligence/i1", params={"days": 8})
    assert invalid.status_code == 422

    missing_task = client.get("/api/v3/price-intelligence/i1", params={"task_id": "missing"})
    assert missing_task.status_code == 404
