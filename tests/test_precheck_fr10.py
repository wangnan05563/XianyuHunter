"""FR-10 执行前检查清单服务网关（T06788）

覆盖：
1. GET precheck 返回 7 项 FR-10 检查（登录态/商品一致性/价格上限/卖家红线/每日额度/重复下单/地址优惠），
   每项 pass/fail/warn 且带修复入口；
2. 卖家黑名单 → fail 且 passed=False；职业卖家信号 → warn 不阻断；
3. 服务端强制：batch confirm=true 也不能绕过（黑名单整批 rejected，不落库）。
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import SellerRow, UserCookieRow, _utcnow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-precheck"

FR10_KEYS = {"login", "consistency", "price", "seller", "quota", "duplicate", "address"}


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "test.db"))
        yield repo
        repo.engine.dispose()


@pytest.fixture
def client(tmp_repo: Repository, monkeypatch) -> TestClient:
    test_settings = Settings(web_token=_TEST_TOKEN)

    monkeypatch.setattr("xianyu_hunter.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", lambda: test_settings, raising=False)

    class _FakeContainer:
        def __init__(self, repo):
            self.repo = repo

            class _EmptyNotifierHub:
                notifiers = []

            self.notifier_hub = _EmptyNotifierHub()

            class _EmptyCollector:
                browser = None

            self.collector = _EmptyCollector()

    app.dependency_overrides[get_container] = lambda: _FakeContainer(tmp_repo)
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


def _seed_full_queue_item(repo, *, item_id="i1", seller_id="s1", price=100.0, is_sold=0,
                          max_price=200.0, with_cookie=True):
    repo.upsert_task({
        "id": "t1", "name": "机会任务", "keyword": "k", "max_price": max_price,
        "cron": "*/1 * * * *", "use_cron": 0, "interval_seconds": 60.0,
        "mode": "confirm", "status": "running", "user_id": "default",
    })
    repo.upsert_item({
        "id": item_id, "task_id": "t1", "title": f"商品-{item_id}", "price": price,
        "first_seen": _utcnow(), "last_seen": _utcnow(), "is_sold": is_sold,
        "user_id": "default", "seller_id": seller_id, "want_cnt": 5, "view_cnt": 100,
    })
    repo.save_evaluation({
        "item_id": item_id, "score": 90, "risk_level": "low",
        "created_at": _utcnow(), "user_id": "default",
    })
    if with_cookie:
        with repo.engine.begin() as conn:
            conn.execute(UserCookieRow.__table__.insert().values(
                user_id="default", host_key=".goofish.com", name="unb",
                value="12345678", path="/", expires=-1, is_secure=1, is_httponly=1,
            ))


def _seed_seller(repo, seller_id="s1", *, in_blacklist=0, on_sale_count=2,
                 post_count_30d=1, bad_review_count=0):
    with repo.engine.begin() as conn:
        conn.execute(insert(SellerRow).values(
            id=seller_id, nick="卖家", in_blacklist=in_blacklist,
            on_sale_count=on_sale_count, post_count_30d=post_count_30d,
            bad_review_count=bad_review_count,
        ))


def _check_map(payload) -> dict[str, dict]:
    return {c["key"]: c for c in payload["checklist"]}


def test_precheck_returns_seven_items_with_fix_entries(tmp_repo, client):
    _seed_full_queue_item(tmp_repo)
    _seed_seller(tmp_repo)

    resp = client.get("/api/opportunities/i1/precheck", params={"action": "approve"},
                      headers=_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["passed"] is True
    checks = _check_map(body)
    assert FR10_KEYS <= set(checks)
    for key in FR10_KEYS:
        c = checks[key]
        assert c["status"] in ("pass", "fail", "warn")
        assert c["fix"] and c["fix"]["label"], f"{key} 缺修复入口"
    assert checks["address"]["label"] == "地址/优惠"
    assert checks["seller"]["label"] == "卖家红线"
    assert checks["consistency"]["label"] == "商品一致性"
    assert checks["price"]["label"] == "价格上限"
    assert checks["duplicate"]["label"] == "重复下单"


def test_precheck_seller_blacklist_blocks_and_sold_item_fails_consistency(tmp_repo, client):
    _seed_full_queue_item(tmp_repo, item_id="i2", seller_id="s2")
    _seed_seller(tmp_repo, "s2", in_blacklist=1)

    body = client.get("/api/opportunities/i2/precheck", headers=_headers()).json()
    assert body["passed"] is False
    seller = _check_map(body)["seller"]
    assert seller["status"] == "fail"
    assert seller["blocking"] is True
    assert seller["fix"]["route"] == "/sellers"

    # 商品已售 → 一致性 fail（同一商品再测）
    with tmp_repo.engine.begin() as conn:
        conn.execute(SellerRow.__table__.update().where(SellerRow.id == "s2")
                     .values(in_blacklist=0))
        from xianyu_hunter.infra.db_models import ItemRow
        conn.execute(ItemRow.__table__.update().where(ItemRow.id == "i2").values(is_sold=1))
    body2 = client.get("/api/opportunities/i2/precheck", headers=_headers()).json()
    assert body2["passed"] is False
    assert _check_map(body2)["consistency"]["status"] == "fail"


def test_precheck_dealer_signals_warn_without_blocking(tmp_repo, client):
    _seed_full_queue_item(tmp_repo, item_id="i3", seller_id="s3")
    _seed_seller(tmp_repo, "s3", on_sale_count=20)

    body = client.get("/api/opportunities/i3/precheck", headers=_headers()).json()
    seller = _check_map(body)["seller"]
    assert seller["status"] == "warn"
    assert body["passed"] is True
    assert "seller" in [w["key"] for w in body["warnings"]]


def test_batch_confirm_cannot_bypass_seller_redline(tmp_repo, client):
    _seed_full_queue_item(tmp_repo, item_id="i4", seller_id="s4")
    _seed_seller(tmp_repo, "s4", in_blacklist=1)

    resp = client.post("/api/opportunities/batch", headers=_headers(), json={
        "action": "approve", "item_ids": ["i4"], "confirm": True,
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "rejected"
    assert body["applied_count"] == 0
    assert _state_status(tmp_repo, "i4") is None


def _state_status(repo, item_id):
    from xianyu_hunter.infra.db_models import OpportunityStateRow
    from sqlalchemy import select
    with repo.engine.connect() as conn:
        row = conn.execute(select(OpportunityStateRow).where(
            OpportunityStateRow.item_id == item_id)).first()
    return row[0].status if row else None


def test_precheck_validates_action(tmp_repo, client):
    _seed_full_queue_item(tmp_repo, item_id="i5")
    assert client.get("/api/opportunities/i5/precheck", params={"action": "buy"},
                      headers=_headers()).status_code == 422
