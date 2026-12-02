"""统一机会队列 API 契约测试（FR-02）

覆盖：
1. 只投影最新 low 评估，同商品不重复；
2. 状态优先级：执行订单 > 已售/过期 > 观察 > 评分/价格不达标 > 待决策；
3. 排序可解释，rank_score = 可省 × 可信度 × 新鲜度；
4. 状态变更后 GET 立即反映；
5. 保存视图可创建、列表、套用、删除；
6. 用户隔离。
"""
from __future__ import annotations

import json
import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text as sa_text

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import (
    OpportunityActionRow,
    OpportunityStateRow,
    PriceHistoryRow,
    UserCookieRow,
    _utcnow,
)
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-opportunities"


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "test.db"))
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

            class _EmptyNotifierHub:
                notifiers = []

            self.notifier_hub = _EmptyNotifierHub()

            class _EmptyCollector:
                browser = None

            self.collector = _EmptyCollector()

    fake = _FakeContainer(tmp_repo)
    app.dependency_overrides[get_container] = lambda: fake
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


def _now():
    return _utcnow()


def _seed_task(repo: Repository, max_price: float = 200.0, user_id: str = "default",
               task_id: str = "t1") -> None:
    repo.upsert_task({
        "id": task_id, "name": "机会任务", "keyword": "k", "max_price": max_price,
        "cron": "*/1 * * * *", "use_cron": 0, "interval_seconds": 60.0,
        "mode": "confirm", "status": "running", "user_id": user_id,
    })


def _seed_item(repo: Repository, item_id: str, *, price: float, first_seen=None, is_sold: int = 0,
               title: str = "", user_id: str = "default", task_id: str = "t1",
               seller_id: str | None = None) -> None:
    repo.upsert_item({
        "id": item_id, "task_id": task_id, "title": title or f"商品-{item_id}", "price": price,
        "first_seen": first_seen or _now(), "last_seen": first_seen or _now(),
        "is_sold": is_sold, "user_id": user_id,
        "want_cnt": 5, "view_cnt": 100,
        **({"seller_id": seller_id} if seller_id else {}),
    })


def _seed_eval(repo: Repository, item_id: str, *, risk_level: str, score: int, created_at=None,
               user_id: str = "default", dimension_scores: dict | None = None) -> None:
    repo.save_evaluation({
        "item_id": item_id, "score": score, "risk_level": risk_level,
        "created_at": created_at or _now(), "user_id": user_id,
        **({"dimension_scores": json.dumps(dimension_scores, ensure_ascii=False)}
           if dimension_scores is not None else {}),
    })


def _seed_order(repo: Repository, item_id: str, *, status: str = "succeeded", user_id: str = "default") -> None:
    repo.upsert_order({
        "id": f"o-{item_id}", "item_id": item_id, "task_id": "t1",
        "price": 100.0, "status": status, "type": "real",
        "created_at": _now(), "user_id": user_id,
    })


def _seed_login_cookie(repo: Repository, user_id: str = "default") -> None:
    with repo.engine.begin() as conn:
        conn.execute(UserCookieRow.__table__.insert().values(
            user_id=user_id, host_key=".goofish.com", name="unb",
            value="12345678", path="/", expires=-1,
            is_secure=1, is_httponly=1,
        ))


def _actions(repo: Repository) -> list[dict]:
    with repo.engine.connect() as conn:
        return [dict(row) for row in conn.execute(
            OpportunityActionRow.__table__.select().order_by(
                OpportunityActionRow.created_at, OpportunityActionRow.id
            )
        ).mappings().all()]


def _states(repo: Repository) -> list[dict]:
    with repo.engine.connect() as conn:
        return [dict(row) for row in conn.execute(
            OpportunityStateRow.__table__.select()
        ).mappings().all()]


def _seed_queue(repo: Repository) -> None:
    _seed_task(repo)
    # 待决策高收益：100 × 0.9 × 1 = 90
    _seed_item(repo, "i_pending", price=100.0)
    _seed_eval(repo, "i_pending", risk_level="low", score=90)
    # 观察候选：80 × 0.8 × 1 = 64
    _seed_item(repo, "i_observe", price=120.0)
    _seed_eval(repo, "i_observe", risk_level="low", score=80)
    # 需核验：评分 60，低于 70
    _seed_item(repo, "i_review", price=150.0)
    _seed_eval(repo, "i_review", risk_level="low", score=60)
    # 已售：已错过
    _seed_item(repo, "i_sold", price=50.0, is_sold=1)
    _seed_eval(repo, "i_sold", risk_level="low", score=95)
    # 已执行：真实成功订单优先于已售
    _seed_item(repo, "i_exec", price=90.0, is_sold=1)
    _seed_eval(repo, "i_exec", risk_level="low", score=85)
    _seed_order(repo, "i_exec", status="succeeded")
    # 超 30 天未决策：已错过
    _seed_item(repo, "i_old", price=80.0, first_seen=_now() - timedelta(days=40))
    _seed_eval(repo, "i_old", risk_level="low", score=88)
    # 最新 high 覆盖旧 low：不入队
    _seed_item(repo, "i_high", price=70.0)
    _seed_eval(repo, "i_high", risk_level="low", score=90, created_at=_now() - timedelta(hours=3))
    _seed_eval(repo, "i_high", risk_level="high", score=20, created_at=_now() - timedelta(hours=1))
    # 多次 low：仍只出现一次，取最新评分 70
    _seed_item(repo, "i_dup", price=100.0)
    _seed_eval(repo, "i_dup", risk_level="low", score=80, created_at=_now() - timedelta(hours=2))
    _seed_eval(repo, "i_dup", risk_level="low", score=70, created_at=_now() - timedelta(hours=1))
    # 其他用户：不得出现
    _seed_task(repo, user_id="other", task_id="t_other")
    _seed_item(repo, "i_other", price=10.0, user_id="other", task_id="t_other")
    _seed_eval(repo, "i_other", risk_level="low", score=99, user_id="other")


def test_queue_projection_status_and_sort(client: TestClient, tmp_repo: Repository) -> None:
    _seed_queue(tmp_repo)
    resp = client.get("/api/opportunities", headers=_auth_headers())
    assert resp.status_code == 200, resp.text
    data = resp.json()

    ids = [item["item_id"] for item in data["items"]]
    assert "i_high" not in ids
    assert "i_other" not in ids
    assert ids.count("i_dup") == 1
    # i_pending / i_observe / i_review / i_sold / i_exec / i_old / i_dup = 7
    assert data["total"] == 7

    by_id = {item["item_id"]: item for item in data["items"]}
    assert by_id["i_pending"]["status"] == "pending"
    assert by_id["i_observe"]["status"] == "pending"  # 尚未人工观察
    assert by_id["i_review"]["status"] == "needs_review"
    assert by_id["i_sold"]["status"] == "missed"
    assert by_id["i_exec"]["status"] == "executed"
    assert by_id["i_old"]["status"] == "missed"
    assert by_id["i_dup"]["score"] == 70

    # 默认综合排序按纯公式，已执行的高可省机会也会排在前面；
    # 页面默认筛选「待决策」时，i_pending 的可省 100 × 0.9 × 1 = 90 应排第一。
    pending_data = client.get("/api/opportunities?status=pending", headers=_auth_headers()).json()
    assert pending_data["items"][0]["item_id"] == "i_pending"
    factors = pending_data["items"][0]["sort_factors"]
    assert factors["expected_saving"] == 100.0
    assert factors["confidence"] == 0.9
    assert factors["freshness"] > 0.99
    assert round(factors["expected_saving"] * factors["confidence"] * factors["freshness"], 2) == 90.0
    assert "rank_score" in data["sort"]["formula"] or "rank_score" in data["sort"]["formula"]
    assert data["counts"]["pending"] == 3  # pending + observe(未人工) + dup
    assert data["counts"]["executed"] == 1
    assert data["counts"]["missed"] == 2
    assert data["counts"]["needs_review"] == 1


def test_status_update_is_real_time(client: TestClient, tmp_repo: Repository) -> None:
    _seed_queue(tmp_repo)
    resp = client.patch("/api/opportunities/i_observe/status",
                        headers=_auth_headers(), json={"status": "observing", "note": "等价再等等"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status_label"] == "观察"

    data = client.get("/api/opportunities?status=observing", headers=_auth_headers()).json()
    assert data["total"] == 1
    assert data["items"][0]["item_id"] == "i_observe"
    assert data["items"][0]["override_note"] == "等价再等等"
    assert data["counts"]["observing"] == 1
    assert data["counts"]["pending"] == 2

    # 恢复待决策：删除覆盖，GET 立即回到 pending
    client.patch("/api/opportunities/i_observe/status",
                 headers=_auth_headers(), json={"status": "pending"})
    data2 = client.get("/api/opportunities?status=pending", headers=_auth_headers()).json()
    assert any(item["item_id"] == "i_observe" for item in data2["items"])


def test_saved_views_apply_and_delete(client: TestClient, tmp_repo: Repository) -> None:
    _seed_queue(tmp_repo)
    created = client.post("/api/opportunities/views", headers=_auth_headers(), json={
        "name": "只看高可省",
        "filters": {"status": "pending", "sort": "saving"},
    })
    assert created.status_code == 200, created.text
    view_id = created.json()["id"]

    views = client.get("/api/opportunities/views", headers=_auth_headers()).json()["views"]
    assert [v["name"] for v in views] == ["只看高可省"]

    applied = client.get(f"/api/opportunities?view_id={view_id}", headers=_auth_headers()).json()
    assert applied["filters"]["status"] == "pending"
    assert applied["filters"]["sort"] == "saving"
    assert applied["items"][0]["item_id"] == "i_pending"
    assert all(item["status"] == "pending" for item in applied["items"])

    deleted = client.delete(f"/api/opportunities/views/{view_id}", headers=_auth_headers())
    assert deleted.status_code == 200
    assert client.get("/api/opportunities/views", headers=_auth_headers()).json()["views"] == []


def test_saved_view_name_conflict_overwrites(client: TestClient, tmp_repo: Repository) -> None:
    _seed_queue(tmp_repo)
    first = client.post("/api/opportunities/views", headers=_auth_headers(), json={
        "name": "我的视图", "filters": {"status": "pending"},
    }).json()
    second = client.post("/api/opportunities/views", headers=_auth_headers(), json={
        "name": "我的视图", "filters": {"status": "executed"},
    }).json()
    assert second["id"] == first["id"]
    views = client.get("/api/opportunities/views", headers=_auth_headers()).json()["views"]
    assert len(views) == 1
    assert views[0]["filters"] == {"status": "executed"}


def test_unknown_status_and_sort_rejected(client: TestClient) -> None:
    assert client.get("/api/opportunities?status=nope", headers=_auth_headers()).status_code == 400
    assert client.get("/api/opportunities?sort=nope", headers=_auth_headers()).status_code == 400


def _seed_detail(repo: Repository) -> None:
    _seed_task(repo, max_price=200.0)
    repo.upsert_seller({
        "id": "s1", "nick": "老卖家", "credit_score": 720, "register_days": 1800,
        "on_sale_count": 3, "sold_count": 42, "post_count_30d": 2,
        "bad_review_count": 0, "in_blacklist": 0,
    })
    _seed_item(repo, "i_pending", price=100.0, seller_id="s1")
    _seed_eval(
        repo, "i_pending", risk_level="low", score=90,
        dimension_scores={"professional": 85, "credit": 90, "dispute": 80, "price": 95},
    )
    for item_id, price in (("i_peer_a", 110.0), ("i_peer_b", 130.0)):
        _seed_item(repo, item_id, price=price, seller_id="s1")
        _seed_eval(repo, item_id, risk_level="low", score=80)
    _seed_item(repo, "i_high", price=70.0, seller_id="s1")
    _seed_eval(repo, "i_high", risk_level="high", score=20)
    with repo.engine.begin() as conn:
        conn.execute(PriceHistoryRow.__table__.insert().values([
            {"item_id": "i_pending", "price": 120.0, "source": "collect",
             "captured_at": _now() - timedelta(days=3), "user_id": "default"},
            {"item_id": "i_pending", "price": 110.0, "source": "collect",
             "captured_at": _now() - timedelta(days=2), "user_id": "default"},
            {"item_id": "i_pending", "price": 100.0, "source": "collect",
             "captured_at": _now() - timedelta(days=1), "user_id": "default"},
        ]))


def test_opportunity_detail_aggregates_evidence(client: TestClient, tmp_repo: Repository) -> None:
    _seed_detail(tmp_repo)
    resp = client.get("/api/opportunities/i_pending/detail", headers=_auth_headers())
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["item_id"] == "i_pending"
    assert data["status"] == "pending"
    assert data["price"] == 100.0
    assert data["price_trend"]["sample_size"] == 3
    assert data["price_trend"]["min_price"] == 100.0
    assert data["price_trend"]["max_price"] == 120.0
    assert data["price_trend"]["latest_price"] == 100.0
    assert data["price_trend"]["points"][-1]["at"]
    assert data["benchmark"]["sample_size"] == 2
    assert data["benchmark"]["median_price"] == 120.0
    assert data["benchmark"]["delta_pct"] == -16.7
    assert data["benchmark"]["as_of"]

    dimensions = data["seller_dimensions"]
    assert [d["key"] for d in dimensions] == ["professional", "credit", "dispute", "price"]
    assert [d["score"] for d in dimensions] == [85, 90, 80, 95]
    assert all(d["factors"] for d in dimensions)
    assert data["risk"]["level"] == "low"
    assert "批量决策" in data["risk"]["suggested_action"]
    assert data["decision_trail"]
    assert all(event["at"] for event in data["decision_trail"])

    assert data["similar"]
    assert {peer["item_id"] for peer in data["similar"]} == {"i_peer_a", "i_peer_b"}
    assert all(peer["price_diff_pct"] is not None for peer in data["similar"])


def test_opportunity_detail_high_risk_and_user_isolation(client: TestClient, tmp_repo: Repository) -> None:
    _seed_detail(tmp_repo)
    high = client.get("/api/opportunities/i_high/detail", headers=_auth_headers())
    assert high.status_code == 200, high.text
    high_data = high.json()
    assert high_data["status"] == "needs_review"
    assert high_data["risk"]["level"] == "high"
    assert high_data["risk"]["suggested_action"]

    _seed_item(tmp_repo, "i_other_detail", price=10.0, user_id="other", task_id="t_other")
    _seed_eval(tmp_repo, "i_other_detail", risk_level="low", score=99, user_id="other")
    assert client.get("/api/opportunities/i_other_detail/detail", headers=_auth_headers()).status_code == 404
    assert client.get("/api/opportunities/no_such_item/detail", headers=_auth_headers()).status_code == 404


def test_batch_observe_and_ignore_have_receipt_and_audit(client: TestClient, tmp_repo: Repository) -> None:
    _seed_queue(tmp_repo)
    observed = client.post("/api/opportunities/batch", headers=_auth_headers(), json={
        "action": "observe",
        "item_ids": ["i_pending", "i_observe"],
        "note": "先观察两天",
        "request_id": "req-observe",
    })
    assert observed.status_code == 200, observed.text
    data = observed.json()
    assert data["status"] == "applied"
    assert data["requested"] == 2
    assert data["succeeded"] == 2
    assert data["applied_count"] == 2
    assert data["audit"]["entries"] == 2
    assert all(item["status_after"] == "observing" for item in data["items"])

    states = _states(tmp_repo)
    assert {state["item_id"] for state in states} == {"i_pending", "i_observe"}
    assert all(state["status"] == "observing" for state in states)
    actions = _actions(tmp_repo)
    assert len(actions) == 2
    assert all(action["status"] == "applied" and action["action"] == "observe" for action in actions)
    assert all(action["note"] == "先观察两天" for action in actions)

    listed = client.get("/api/opportunities?status=observing", headers=_auth_headers()).json()
    assert {item["item_id"] for item in listed["items"]} == {"i_pending", "i_observe"}

    ignored = client.post("/api/opportunities/batch", headers=_auth_headers(), json={
        "action": "ignore",
        "item_ids": ["i_dup"],
        "note": "重复款，忽略",
    })
    assert ignored.status_code == 200, ignored.text
    ignored_data = ignored.json()
    assert ignored_data["status"] == "applied"
    detail = client.get("/api/opportunities/i_dup/detail", headers=_auth_headers()).json()
    assert detail["status"] == "missed"
    assert "人工忽略" in detail["status_reason"]
    assert detail["decision"]["action"] == "ignored"
    assert detail["decision"]["label"] == "已忽略"


def test_batch_approve_requires_confirmation_then_applies_atomically(
    client: TestClient, tmp_repo: Repository
) -> None:
    _seed_queue(tmp_repo)
    _seed_login_cookie(tmp_repo)
    payload = {
        "action": "approve",
        "item_ids": ["i_pending", "i_observe"],
        "request_id": "req-approve",
    }

    preflight = client.post("/api/opportunities/batch", headers=_auth_headers(), json=payload)
    assert preflight.status_code == 200, preflight.text
    before = preflight.json()
    assert before["status"] == "confirmation_required"
    assert before["requires_confirmation"] is True
    assert before["succeeded"] == 0
    assert before["audit"]["entries"] == 0
    assert all(item["passed"] for item in before["items"])
    keys = {check["key"] for check in before["items"][0]["checks"]}
    assert {"queue", "state", "price", "login", "duplicate", "quota", "address"} <= keys
    assert not _states(tmp_repo)
    assert not _actions(tmp_repo)

    confirmed = client.post(
        "/api/opportunities/batch", headers=_auth_headers(), json={**payload, "confirm": True},
    )
    assert confirmed.status_code == 200, confirmed.text
    applied = confirmed.json()
    assert applied["status"] == "applied"
    assert applied["succeeded"] == 2
    assert applied["audit"]["entries"] == 2
    assert all(item["decision_after"]["action"] == "approved" for item in applied["items"])
    states = _states(tmp_repo)
    assert {state["status"] for state in states} == {"approved"}
    assert len(_actions(tmp_repo)) == 2
    listed = client.get("/api/opportunities?status=pending", headers=_auth_headers()).json()
    pending = {item["item_id"]: item for item in listed["items"]}
    assert pending["i_pending"]["decision"]["label"] == "已批准待执行"
    assert pending["i_observe"]["decision"]["action"] == "approved"

    # 重复批准：整批拒绝，不覆盖已有批准状态
    again = client.post(
        "/api/opportunities/batch", headers=_auth_headers(), json={**payload, "confirm": True},
    )
    assert again.status_code == 200, again.text
    rejected = again.json()
    assert rejected["status"] == "rejected"
    assert rejected["succeeded"] == 0
    assert all(item["decision"] and item["decision"]["action"] == "approved" for item in rejected["items"])
    assert {state["status"] for state in _states(tmp_repo)} == {"approved"}
    assert len(_actions(tmp_repo)) == 4


def test_batch_approve_preflight_rejects_before_confirmation_when_check_fails(
    client: TestClient, tmp_repo: Repository
) -> None:
    _seed_queue(tmp_repo)
    _seed_login_cookie(tmp_repo)
    resp = client.post("/api/opportunities/batch", headers=_auth_headers(), json={
        "action": "approve",
        "item_ids": ["i_pending", "i_review"],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "rejected"
    assert data["requires_confirmation"] is False
    assert data["succeeded"] == 0
    assert _states(tmp_repo) == []
    actions = _actions(tmp_repo)
    assert len(actions) == 2
    assert all(action["status"] == "rejected" for action in actions)
    review_item = next(item for item in data["items"] if item["item_id"] == "i_review")
    assert review_item["passed"] is False


def test_batch_approve_rejects_whole_batch_when_any_item_fails(
    client: TestClient, tmp_repo: Repository
) -> None:
    _seed_queue(tmp_repo)
    _seed_login_cookie(tmp_repo)
    resp = client.post("/api/opportunities/batch", headers=_auth_headers(), json={
        "action": "approve",
        "item_ids": ["i_pending", "i_review"],
        "confirm": True,
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "rejected"
    assert data["succeeded"] == 0
    assert data["failed"] == 2
    states = {state["item_id"]: state for state in _states(tmp_repo)}
    assert states == {}
    actions = _actions(tmp_repo)
    assert len(actions) == 2
    assert all(action["status"] == "rejected" for action in actions)
    review_item = next(item for item in data["items"] if item["item_id"] == "i_review")
    assert review_item["passed"] is False
    assert any(check["status"] == "fail" for check in review_item["checks"])


def test_batch_dry_run_records_dry_run_orders_without_real_orders(
    client: TestClient, tmp_repo: Repository
) -> None:
    _seed_queue(tmp_repo)
    _seed_login_cookie(tmp_repo)
    today_start = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    real_before = tmp_repo.count_real_orders_since(today_start, user_id="default")
    resp = client.post("/api/opportunities/batch", headers=_auth_headers(), json={
        "action": "dry_run",
        "item_ids": ["i_pending", "i_observe"],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "applied"
    assert data["succeeded"] == 2
    assert "不产生真实订单" in data["message"]
    assert all(item["decision_after"]["label"] == "演练已登记" for item in data["items"])

    with tmp_repo.engine.connect() as conn:
        dry_count = conn.execute(
            sa_text("SELECT COUNT(1) FROM orders WHERE type='dry_run'")
        ).scalar()
    assert dry_count == 2
    real_after = tmp_repo.count_real_orders_since(today_start, user_id="default")
    assert real_after == real_before
    states = {state["item_id"]: state["status"] for state in _states(tmp_repo)}
    assert states == {"i_pending": "dry_run", "i_observe": "dry_run"}


def test_batch_unknown_item_rejects_whole_batch_without_state_write(
    client: TestClient, tmp_repo: Repository
) -> None:
    _seed_queue(tmp_repo)
    resp = client.post("/api/opportunities/batch", headers=_auth_headers(), json={
        "action": "ignore",
        "item_ids": ["i_pending", "missing-item"],
    })
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["status"] == "rejected"
    assert data["succeeded"] == 0
    assert data["failed"] == 2
    assert data["items"][1]["item_id"] == "missing-item"
    assert any(check["key"] == "queue" and check["status"] == "fail"
               for check in data["items"][1]["checks"])
    assert _states(tmp_repo) == []
    assert len(_actions(tmp_repo)) == 2


def test_queue_large_candidate_set_uses_sql_pushdown(
    client: TestClient, tmp_repo: Repository, monkeypatch,
) -> None:
    """T06886：候选量 >1000 时走 SQL 下推分页，响应契约与旧路径一致。"""
    from xianyu_hunter.web.routes import api_opportunities as opp_api

    _seed_task(tmp_repo, max_price=200.0)
    for i in range(1002):
        item_id = f"bulk-{i:04d}"
        _seed_item(
            tmp_repo, item_id, price=100.0,
            first_seen=_now() - timedelta(minutes=i % 600),
            title=f"批量商品-{i}",
        )
        _seed_eval(tmp_repo, item_id, risk_level="low", score=90)

    monkeypatch.setattr(opp_api, "_QUEUE_PUSHDOWN_THRESHOLD", 1000)
    pushed = client.get("/api/opportunities?limit=50", headers=_auth_headers())
    assert pushed.status_code == 200, pushed.text
    pushed_data = pushed.json()
    assert pushed_data["total"] == 1002
    assert len(pushed_data["items"]) == 50
    assert pushed_data["counts"]["pending"] == 1002
    assert all(item["status"] == "pending" for item in pushed_data["items"])

    monkeypatch.setattr(opp_api, "_QUEUE_PUSHDOWN_THRESHOLD", 10**9)
    baseline = client.get("/api/opportunities?limit=50", headers=_auth_headers())
    assert baseline.status_code == 200, baseline.text
    baseline_data = baseline.json()
    assert baseline_data["total"] == pushed_data["total"]
    assert [item["item_id"] for item in baseline_data["items"][:10]] == [
        item["item_id"] for item in pushed_data["items"][:10]
    ]

    monkeypatch.setattr(opp_api, "_QUEUE_PUSHDOWN_THRESHOLD", 1000)
    filtered = client.get(
        "/api/opportunities?status=pending&limit=50", headers=_auth_headers()
    )
    assert filtered.status_code == 200, filtered.text
    filtered_data = filtered.json()
    assert filtered_data["total"] == 1002
    assert len(filtered_data["items"]) == 50
    assert filtered_data["counts"]["pending"] == 1002


def test_queue_large_mixed_status_sort_and_filters_contract(
    client: TestClient, tmp_repo: Repository, monkeypatch,
) -> None:
    """T06886：大候选下的混合状态、白名单排序与 task/q 过滤，下推路径须与旧路径逐字段一致。"""
    from xianyu_hunter.web.routes import api_opportunities as opp_api

    _seed_task(tmp_repo, max_price=500.0)
    for i in range(1200):
        item_id = f"mix-{i:04d}"
        _seed_item(
            tmp_repo, item_id, price=50.0 + (i % 400),
            first_seen=_now() - timedelta(minutes=i % 500),
            title=f"混合商品-{i}",
        )
        _seed_eval(tmp_repo, item_id, risk_level="low", score=70 + (i % 31))

    sold_ids = [f"mix-{i:04d}" for i in range(5)]
    old_ids = [f"mix-{i:04d}" for i in range(5, 10)]
    low_score_ids = [f"mix-{i:04d}" for i in range(10, 15)]
    observing_ids = [f"mix-{i:04d}" for i in range(15, 20)]
    over_target_ids = [f"mix-{i:04d}" for i in range(20, 25)]
    executed_ids = [f"mix-{i:04d}" for i in range(25, 30)]

    with tmp_repo.engine.begin() as conn:
        for item_id in sold_ids:
            conn.execute(sa_text("UPDATE items SET is_sold = 1 WHERE id = :id"), {"id": item_id})
        for item_id in old_ids:
            conn.execute(
                sa_text("UPDATE items SET first_seen = :first_seen, last_seen = :first_seen WHERE id = :id"),
                {"id": item_id, "first_seen": (_now() - timedelta(days=40)).isoformat(sep=" ")},
            )
        for item_id in low_score_ids:
            conn.execute(
                sa_text("UPDATE evaluations SET score = 60 WHERE item_id = :id"), {"id": item_id}
            )
        for item_id in over_target_ids:
            conn.execute(sa_text("UPDATE items SET price = 600.0 WHERE id = :id"), {"id": item_id})
        conn.execute(OpportunityStateRow.__table__.insert().values([
            {"user_id": "default", "item_id": item_id, "status": "observing"}
            for item_id in observing_ids
        ]))
    for item_id in executed_ids:
        _seed_order(tmp_repo, item_id, status="succeeded")

    expected_counts = {
        "pending": 1170, "observing": 5, "needs_review": 10, "executed": 5, "missed": 10,
    }

    def fetch(params: dict) -> dict:
        resp = client.get("/api/opportunities", headers=_auth_headers(), params=params)
        assert resp.status_code == 200, resp.text
        data = resp.json()
        return {
            "total": data["total"],
            "counts": data["counts"],
            "ids": [item["item_id"] for item in data["items"]],
            "statuses": [item["status"] for item in data["items"]],
        }

    monkeypatch.setattr(opp_api, "_QUEUE_PUSHDOWN_THRESHOLD", 10**9)
    baseline_cases = {
        "score_desc": fetch({"limit": 50, "sort": "score", "order": "desc"}),
        "score_asc": fetch({"limit": 50, "sort": "score", "order": "asc"}),
        "saving_desc": fetch({"limit": 50, "sort": "saving", "order": "desc"}),
        "confidence_desc": fetch({"limit": 50, "sort": "confidence", "order": "desc"}),
        "price_asc": fetch({"limit": 50, "sort": "price_asc", "order": "desc"}),
        "first_seen_asc": fetch({"limit": 50, "sort": "first_seen", "order": "asc"}),
        "needs_review": fetch({"limit": 50, "status": "needs_review"}),
        "missed": fetch({"limit": 50, "status": "missed"}),
        "keyword": fetch({"limit": 50, "q": "混合商品-15"}),
        "task": fetch({"limit": 50, "task_id": "t1"}),
    }
    assert baseline_cases["score_desc"]["total"] == 1200
    assert baseline_cases["score_desc"]["counts"] == expected_counts
    assert baseline_cases["needs_review"]["total"] == 10
    assert baseline_cases["missed"]["total"] == 10
    assert baseline_cases["keyword"]["total"] == 11
    assert baseline_cases["task"]["total"] == 1200

    monkeypatch.setattr(opp_api, "_QUEUE_PUSHDOWN_THRESHOLD", 1000)
    pushed_cases = {
        "score_desc": fetch({"limit": 50, "sort": "score", "order": "desc"}),
        "score_asc": fetch({"limit": 50, "sort": "score", "order": "asc"}),
        "saving_desc": fetch({"limit": 50, "sort": "saving", "order": "desc"}),
        "confidence_desc": fetch({"limit": 50, "sort": "confidence", "order": "desc"}),
        "price_asc": fetch({"limit": 50, "sort": "price_asc", "order": "desc"}),
        "first_seen_asc": fetch({"limit": 50, "sort": "first_seen", "order": "asc"}),
        "needs_review": fetch({"limit": 50, "status": "needs_review"}),
        "missed": fetch({"limit": 50, "status": "missed"}),
        "keyword": fetch({"limit": 50, "q": "混合商品-15"}),
        "task": fetch({"limit": 50, "task_id": "t1"}),
    }

    for case, baseline in baseline_cases.items():
        pushed = pushed_cases[case]
        assert pushed["total"] == baseline["total"], case
        assert pushed["counts"] == baseline["counts"], case
        assert pushed["ids"] == baseline["ids"], case
        assert pushed["statuses"] == baseline["statuses"], case
