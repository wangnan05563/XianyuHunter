from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert

from xianyu_hunter.infra.db_models import PriceHistoryRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.evidence_card import EvidenceCardService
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
    assert ok.json()["benchmark"]["price_type"] == "listing"

    invalid = client.get("/api/v3/price-intelligence/i1", params={"days": 8})
    assert invalid.status_code == 422

    missing_task = client.get("/api/v3/price-intelligence/i1", params={"task_id": "missing"})
    assert missing_task.status_code == 404


def _seed_item(repo, item_id, *, title, price, user_id="alice", task_id="t1", is_sold=0):
    repo.upsert_item({
        "id": item_id,
        "task_id": task_id,
        "title": title,
        "price": price,
        "user_id": user_id,
        "is_sold": is_sold,
    })


def test_benchmark_uses_latest_unsold_listing_samples_and_explains_outliers(repo):
    _seed_item(repo, "current", title="iPhone 14 128GB 黑色", price=3000)
    _seed_item(repo, "old-only", title="iPhone 14 128GB 黑色", price=3000)
    for index, price in enumerate([3000, 3100, 3200, 3300, 3400, 10000], start=1):
        _seed_item(repo, f"peer-{index}", title=f"iPhone 14 128GB 黑色 {index}", price=price)
    _seed_item(repo, "sold", title="iPhone 14 128GB 黑色 已售", price=3000, is_sold=1)
    _seed_item(repo, "other-user", title="iPhone 14 128GB 黑色 其他用户", price=3000, user_id="bob")
    _seed_item(repo, "unrelated", title="Nike 运动鞋 42码", price=3000)
    repo.upsert_task({
        "id": "t1", "name": "手机", "keyword": "iPhone 14", "max_price": 3500, "user_id": "alice",
    })
    _seed_snapshots(repo, [
        ("current", 3000, "collect", "alice", 0),
        ("old-only", 3000, "collect", "alice", 120),
        ("peer-1", 9999, "collect", "alice", 120),
        ("peer-1", 3000, "collect", "alice", 1),
        ("peer-2", 3100, "collect", "alice", 1),
        ("peer-3", 3200, "collect", "alice", 1),
        ("peer-4", 3300, "collect", "alice", 1),
        ("peer-5", 3400, "collect", "alice", 1),
        ("peer-6", 10000, "collect", "alice", 1),
        ("sold", 3000, "collect", "alice", 0),
        ("other-user", 3000, "collect", "bob", 0),
        ("unrelated", 3000, "collect", "alice", 0),
    ])

    result = PriceIntelligenceService(repo).build(
        "current", days=30, user_id="alice", task=repo.get_task("t1", user_id="alice"),
    )
    benchmark = result["benchmark"]

    assert benchmark["price_type"] == "listing"
    assert benchmark["tier"] == "market"
    assert benchmark["label"] == "市场基准"
    assert benchmark["sample_count"] == 5
    assert benchmark["matched_count"] == 6
    assert benchmark["excluded_count"] == 1
    assert benchmark["median_price"] == 3200.0
    assert benchmark["p25_price"] == 3100.0
    assert benchmark["p75_price"] == 3300.0
    assert benchmark["current_percentile"] == 20.0
    assert benchmark["current_vs_median_pct"] == -6.2
    assert benchmark["outlier_rule"]["applied"] is True
    assert benchmark["outlier_rule"]["lower_bound"] == 2750.0
    assert benchmark["outlier_rule"]["upper_bound"] == 3750.0
    assert [sample["item_id"] for sample in benchmark["excluded_samples"]] == ["peer-6"]
    assert "IQR" in benchmark["outlier_rule"]["explanation"]
    assert "不代表平台成交价" in benchmark["note"]
    assert benchmark["confidence"]["label"] == "中"
    assert len(benchmark["confidence"]["factors"]) == 3


def test_benchmark_degrades_four_samples_to_reference_without_outlier_removal(repo):
    _seed_item(repo, "current", title="iPhone 14 128GB 黑色", price=3000)
    for index, price in enumerate([2900, 3000, 3100, 3200], start=1):
        _seed_item(repo, f"peer-{index}", title=f"iPhone 14 128GB 黑色 {index}", price=price)
    repo.upsert_task({
        "id": "t1", "name": "手机", "keyword": "iPhone 14", "user_id": "alice",
    })
    _seed_snapshots(repo, [
        ("current", 3000, "collect", "alice", 0),
        *[(f"peer-{index}", price, "collect", "alice", 1)
          for index, price in enumerate([2900, 3000, 3100, 3200], start=1)],
    ])

    benchmark = PriceIntelligenceService(repo).build(
        "current", days=30, user_id="alice", task=repo.get_task("t1", user_id="alice"),
    )["benchmark"]

    assert benchmark["tier"] == "reference"
    assert benchmark["label"] == "参考价"
    assert benchmark["sample_count"] == 4
    assert benchmark["median_price"] == 3050.0
    assert benchmark["outlier_rule"]["applied"] is False
    assert "少于 5" in benchmark["outlier_rule"]["explanation"]
    assert "参考价" in benchmark["insufficient_reason"]
    assert benchmark["confidence"]["score"] <= 49


def test_benchmark_excludes_non_positive_prices_and_marks_empty_state(repo):
    _seed_item(repo, "current", title="iPhone 14 128GB 黑色", price=3000)
    _seed_item(repo, "peer", title="iPhone 14 128GB 黑色 1", price=0)
    repo.upsert_task({
        "id": "t1", "name": "手机", "keyword": "iPhone 14", "user_id": "alice",
    })
    _seed_snapshots(repo, [
        ("current", 3000, "collect", "alice", 0),
        ("peer", 0, "collect", "alice", 1),
    ])

    benchmark = PriceIntelligenceService(repo).build(
        "current", days=30, user_id="alice", task=repo.get_task("t1", user_id="alice"),
    )["benchmark"]

    assert benchmark["tier"] == "unavailable"
    assert benchmark["sample_count"] == 0
    assert benchmark["matched_count"] == 1
    assert benchmark["excluded_count"] == 1
    assert benchmark["excluded_samples"][0]["reason"] == "无效在售价：价格必须大于 0"
    assert benchmark["outlier_rule"]["applied"] is False


# ── FR-08 降价提醒配置 API ────────────────────────────────────────────────

def _mk_alert_client(repo):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_container] = lambda: SimpleNamespace(repo=repo)
    return TestClient(app)


def _seed_alert_scenario(repo, *, user_id="default", item_id="ia1", task_id="ta1",
                         task_threshold=None):
    repo.upsert_task({
        "id": task_id, "name": task_id, "keyword": "k", "user_id": user_id,
        "price_config": (
            __import__("json").dumps({"price_drop_threshold": task_threshold})
            if task_threshold is not None else None
        ),
    })
    repo.upsert_item({
        "id": item_id, "task_id": task_id, "title": "商品A", "price": 100.0,
        "user_id": user_id,
    })
    repo.upsert_task_link(task_id, "item", item_id, user_id=user_id)


def test_alert_config_inherits_task_threshold_then_overrides_per_item(repo):
    """FR-08：任务级阈值默认生效，商品级覆盖优先，null 恢复继承"""
    _seed_alert_scenario(repo, task_threshold=0.1)
    client = _mk_alert_client(repo)

    g = client.get("/api/v3/price-intelligence/ia1/alert-config", params={"task_id": "ta1"})
    assert g.status_code == 200, g.text
    body = g.json()
    assert body["source"] == "task"
    assert body["task_threshold"] == pytest.approx(0.1)
    assert body["item_threshold"] is None
    assert body["effective_threshold"] == pytest.approx(0.1)

    put = client.put(
        "/api/v3/price-intelligence/ia1/alert-config",
        params={"task_id": "ta1"},
        json={"threshold": 0.25},
    )
    assert put.status_code == 200, put.text
    assert put.json()["source"] == "item"
    assert put.json()["effective_threshold"] == pytest.approx(0.25)
    assert put.json()["item_threshold"] == pytest.approx(0.25)

    reset = client.put(
        "/api/v3/price-intelligence/ia1/alert-config",
        params={"task_id": "ta1"},
        json={"threshold": None},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["source"] == "task"
    assert reset.json()["item_threshold"] is None


def test_alert_config_requires_task_ownership_and_valid_threshold(repo):
    """FR-08：跨用户/未关联商品/越界阈值 → 404 / 422"""
    _seed_alert_scenario(repo, user_id="alice", task_threshold=0.05)
    client = _mk_alert_client(repo)
    other_link = client.get(
        "/api/v3/price-intelligence/no-such-item/alert-config",
        params={"task_id": "ta1"},
    )
    assert other_link.status_code == 404

    missing_task = client.get(
        "/api/v3/price-intelligence/ia1/alert-config",
        params={"task_id": "missing-task"},
    )
    assert missing_task.status_code == 404

    bad_range = client.put(
        "/api/v3/price-intelligence/ia1/alert-config",
        params={"task_id": "ta1"},
        json={"threshold": 1.2},
    )
    assert bad_range.status_code == 422


# ---- T06787 FR-09 价格证据卡 ----

def _seed_card_fixture(repo):
    _seed_item(repo, "current", title="iPhone 14 128GB 黑色", price=3000)
    for index, price in enumerate([2800, 2900, 3000, 3100, 3200, 9000], start=1):
        _seed_item(repo, f"peer-{index}", title=f"iPhone 14 128GB 黑色 {index}", price=price, task_id="t1")
    _seed_snapshots(repo, [
        ("current", 3200.0, "collect", "alice", 3),
        ("current", 3000.0, "detail", "alice", 1),
        ("peer-1", 2800, "collect", "alice", 2),
        ("peer-2", 2900, "collect", "alice", 2),
        ("peer-3", 3000, "collect", "alice", 2),
        ("peer-4", 3100, "collect", "alice", 2),
        ("peer-5", 3200, "collect", "alice", 2),
        ("peer-6", 9000, "collect", "alice", 2),
    ])
    repo.upsert_task({
        "id": "t1", "name": "任务", "keyword": "iPhone 14", "max_price": 3100.0, "user_id": "alice",
    })


def test_evidence_card_service_assembles_whitelist_and_scrubs(repo):
    _seed_card_fixture(repo)
    result = EvidenceCardService(repo).build(
        "current", days=30, user_id="alice", task=repo.get_task("t1", user_id="alice"),
    )
    card = result["card"]

    assert card["title"] == "iPhone 14 128GB 黑色"
    assert card["current_price"]["price"] == 3000.0
    assert card["current_price"]["ts"] is not None
    b = card["benchmark"]
    assert b["median_price"] is not None
    assert b["current_percentile"] is not None
    assert b["sample_count"] >= 1
    assert b["updated_at"] is not None
    assert {"score", "label"} <= set(b["confidence"])
    assert card["sources"]["item_url"].endswith("/item?id=current") or "current" in card["sources"]["item_url"]
    assert card["sources"]["evidence_link"] == "/items?task=t1&focus=current&days=30"

    # NFR-07 脱敏：白名单外字段不得混入卡片数据本体（渲染文案自述"不含账号"除外）
    dumped = json.dumps(card, ensure_ascii=False)
    for forbidden in ("cookie", "token", "address", "seller", "user_id", "alice"):
        assert forbidden not in dumped.lower(), f"敏感字段泄漏: {forbidden}"

    md = result["markdown"]
    for fragment in ("价格证据卡", "¥3000.00", "市场基准", "分位", "样本量", "快照时间", "可信度", "goofish.com"):
        assert fragment in md


def test_evidence_card_route_json_md_and_validation(repo):
    _seed_card_fixture(repo)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_container] = lambda: SimpleNamespace(repo=repo)
    client = TestClient(app)

    ok = client.get("/api/v3/price-intelligence/current/evidence-card", params={"days": 30, "task_id": "t1"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["card"]["item_id"] == "current"

    md = client.get("/api/v3/price-intelligence/current/evidence-card", params={"format": "md"})
    assert md.status_code == 200
    assert md.headers["content-type"].startswith("text/markdown")
    assert "价格证据卡" in md.text

    assert client.get(
        "/api/v3/price-intelligence/current/evidence-card", params={"days": 15},
    ).status_code == 422
    assert client.get(
        "/api/v3/price-intelligence/current/evidence-card", params={"task_id": "missing"},
    ).status_code == 404
