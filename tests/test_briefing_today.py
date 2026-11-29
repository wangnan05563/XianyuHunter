"""今日简报聚合接口契约测试（FR-01）

覆盖：
1. 五个数字的口径：新增机会 / 待决策 / 已执行 / 风险拦截 / 预计可省；
2. 同一商品多次评估时取最新一条，旧结论不重复计数；
3. 已售、已有真实订单的商品不进入待决策与预计可省；
4. 多用户隔离；
5. 无数据时明确空态；
6. Markdown 导出可下载。
"""
from __future__ import annotations

import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import _utcnow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.app import app
from xianyu_hunter.web.cache import invalidate_stats_cache
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-briefing-today"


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
    invalidate_stats_cache()
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()
    invalidate_stats_cache()


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


def _today_start():
    return _utcnow().replace(hour=0, minute=0, second=0, microsecond=0)


def _seed_task(repo: Repository, task_id: str = "t1", *, max_price: float = 200.0,
               user_id: str = "default") -> None:
    repo.upsert_task({
        "id": task_id,
        "name": f"任务-{task_id}",
        "keyword": "测试关键词",
        "max_price": max_price,
        "cron": "*/1 * * * *",
        "use_cron": 0,
        "interval_seconds": 60.0,
        "mode": "confirm",
        "status": "running",
        "user_id": user_id,
    })


def _seed_item(repo: Repository, item_id: str, *, price: float, first_seen,
               task_id: str = "t1", is_sold: int = 0, user_id: str = "default") -> None:
    repo.upsert_item({
        "id": item_id,
        "task_id": task_id,
        "title": f"商品-{item_id}",
        "price": price,
        "first_seen": first_seen,
        "last_seen": first_seen,
        "is_sold": is_sold,
        "user_id": user_id,
    })


def _seed_eval(repo: Repository, item_id: str, *, risk_level: str, score: int = 80,
               created_at=None, user_id: str = "default") -> None:
    repo.save_evaluation({
        "item_id": item_id,
        "score": score,
        "risk_level": risk_level,
        "created_at": created_at or _utcnow(),
        "user_id": user_id,
    })


def _seed_order(repo: Repository, order_id: str, item_id: str, *, status: str = "succeeded",
                created_at=None, user_id: str = "default", type_: str = "real") -> None:
    repo.upsert_order({
        "id": order_id,
        "item_id": item_id,
        "task_id": "t1",
        "price": 100.0,
        "status": status,
        "type": type_,
        "created_at": created_at or _utcnow(),
        "user_id": user_id,
    })


def test_briefing_metrics_and_recommendations(client: TestClient, tmp_repo: Repository) -> None:
    """五项数字同时成立，推荐按可省金额倒序。"""
    today = _today_start()
    _seed_task(tmp_repo)
    # 新机会：今天首见、最新 low、目标价高于现价
    _seed_item(tmp_repo, "i_new", price=100.0, first_seen=today + timedelta(hours=1))
    _seed_eval(tmp_repo, "i_new", risk_level="low", score=90)
    # 老机会：跨天待决策，仍应计入待决策与可省
    _seed_item(tmp_repo, "i_old", price=120.0, first_seen=today - timedelta(days=2))
    _seed_eval(tmp_repo, "i_old", risk_level="low", score=75)
    # 高风险：进入风险拦截，不进入待决策
    _seed_item(tmp_repo, "i_risk", price=10.0, first_seen=today)
    _seed_eval(tmp_repo, "i_risk", risk_level="high", score=30)
    # 已售：即使 low 也不进入机会
    _seed_item(tmp_repo, "i_sold", price=50.0, first_seen=today, is_sold=1)
    _seed_eval(tmp_repo, "i_sold", risk_level="low", score=95)
    # 已执行：今天 successful 真实订单，计入已执行，不再待决策
    _seed_item(tmp_repo, "i_done", price=90.0, first_seen=today)
    _seed_eval(tmp_repo, "i_done", risk_level="low", score=88)
    _seed_order(tmp_repo, "o_done", "i_done", status="succeeded", created_at=today + timedelta(hours=2))
    # 失败订单可重新决策：仍算待决策
    _seed_item(tmp_repo, "i_retry", price=130.0, first_seen=today - timedelta(days=1))
    _seed_eval(tmp_repo, "i_retry", risk_level="low", score=70)
    _seed_order(tmp_repo, "o_retry", "i_retry", status="failed", created_at=today)

    resp = client.get("/api/briefing/today", headers=_auth_headers())
    assert resp.status_code == 200, resp.text
    data = resp.json()

    metrics = data["metrics"]
    # 新机会：i_new / i_done / i_risk 今天首见且 low（i_done 虽已执行，仍是今天新发现的机会）
    assert metrics["new_opportunities"] == 2  # i_new、i_done
    # 待决策：i_new、i_old、i_retry；i_done 已有成功订单，i_risk high，i_sold 已售
    assert metrics["pending_decisions"] == 3
    assert metrics["executed_today"] == 1
    assert metrics["risk_blocked_today"] == 1
    # 可省：i_new 100 + i_old 80 + i_retry 70
    assert metrics["estimated_savings"] == 250.0
    assert data["data_notes"]["estimated_savings_samples"] == 3

    # 推荐按可省金额倒序：i_new(100) > i_old(80) > i_retry(70)
    assert [r["item_id"] for r in data["recommended"]] == ["i_new", "i_old", "i_retry"]
    assert data["recommended"][0]["estimated_saving"] == 100.0
    assert data["empty"] is False
    assert data["headline"].startswith("今天先看 3 个待决策机会")


def test_briefing_uses_latest_evaluation(client: TestClient, tmp_repo: Repository) -> None:
    """同一商品先 high 后 low，应只按最新 low 计算，不重复计风险。"""
    today = _today_start()
    _seed_task(tmp_repo)
    _seed_item(tmp_repo, "i_flip", price=100.0, first_seen=today)
    _seed_eval(tmp_repo, "i_flip", risk_level="high", score=40,
               created_at=today + timedelta(hours=1))
    _seed_eval(tmp_repo, "i_flip", risk_level="low", score=90,
               created_at=today + timedelta(hours=3))

    data = client.get("/api/briefing/today", headers=_auth_headers()).json()
    assert data["metrics"]["pending_decisions"] == 1
    assert data["metrics"]["risk_blocked_today"] == 0
    assert data["metrics"]["estimated_savings"] == 100.0


def test_briefing_user_isolation(client: TestClient, tmp_repo: Repository) -> None:
    """其他用户的商品/评估/订单不得进入当前用户简报。"""
    today = _today_start()
    _seed_task(tmp_repo, "t_other", max_price=300.0, user_id="other")
    _seed_item(tmp_repo, "i_other", price=100.0, first_seen=today, task_id="t_other", user_id="other")
    _seed_eval(tmp_repo, "i_other", risk_level="low", score=90, user_id="other")
    _seed_order(tmp_repo, "o_other", "i_other", status="succeeded", user_id="other")

    data = client.get("/api/briefing/today", headers=_auth_headers()).json()
    assert data["metrics"] == {
        "new_opportunities": 0,
        "pending_decisions": 0,
        "executed_today": 0,
        "risk_blocked_today": 0,
        "estimated_savings": 0.0,
    }
    assert data["empty"] is True
    assert data["empty_state"]["action"]["route"] == "/tasks"


def test_briefing_empty_state(client: TestClient) -> None:
    """完全无数据时给出明确空态与下一步动作，不返回空白表格。"""
    data = client.get("/api/briefing/today", headers=_auth_headers()).json()
    assert data["empty"] is True
    assert data["empty_state"]["title"] == "今天还没有机会数据"
    assert data["recommended"] == []
    assert "今天暂时没有新机会" in data["headline"]


def test_briefing_markdown_export(client: TestClient, tmp_repo: Repository) -> None:
    """Markdown 导出可下载，且包含五个数字与数据来源说明。"""
    today = _today_start()
    _seed_task(tmp_repo)
    _seed_item(tmp_repo, "i1", price=100.0, first_seen=today)
    _seed_eval(tmp_repo, "i1", risk_level="low", score=88)

    resp = client.get("/api/briefing/today.md", headers=_auth_headers())
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/markdown")
    assert "attachment; filename=" in resp.headers["content-disposition"]
    text = resp.text
    assert "# 今日简报" in text
    assert "| 待决策 | 1 |" in text
    assert "数据来源：本机 SQLite" in text
