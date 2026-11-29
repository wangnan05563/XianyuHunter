"""全局三通道暂停（FR-05）测试

覆盖：
1. RiskGuard 持久化 / 缓存失效 / 审计事件；
2. API 契约：状态读取、暂停原因必填、恢复二次确认、恢复后状态；
3. 调度器：全局采集暂停时新任务不能启动；
4. Buyer：执行暂停时直接失败且不产生订单；
5. Worker：三通道读取 helper 按 scope 生效。
"""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from xianyu_hunter.config import Settings
from xianyu_hunter.domain.task import Task, TaskMode, TaskStatus
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.buyer import Buyer
from xianyu_hunter.modules.risk_guard import PauseChange, RiskGuard
from xianyu_hunter.modules.scheduler import ResumeBlockedError, TaskScheduler
from xianyu_hunter.modules.worker import TaskWorker
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-risk"


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "risk.db"))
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
            self.event_bus = None
            self.risk_guard = RiskGuard(repo=repo, event_bus=None)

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


def test_risk_guard_persists_and_audits(tmp_repo: Repository) -> None:
    guard = RiskGuard(repo=tmp_repo, cache_seconds=0.1)
    assert guard.status()["any_paused"] is False

    result = guard.apply(
        [PauseChange("collect", True), PauseChange("execute", True)],
        "平台风控告警",
        by="tester",
    )
    assert result["audit_entries"] == 2
    assert guard.is_paused("collect") is True
    assert guard.is_paused("evaluate") is False
    assert guard.is_paused("execute") is True
    assert guard.paused_reason("execute") == "平台风控告警"

    # 写后缓存必须失效，否则 worker 在暂停后还会继续跑
    guard.apply([PauseChange("collect", False)], "手动恢复")
    assert guard.is_paused("collect") is False

    with tmp_repo.engine.connect() as conn:
        rows = conn.exec_driver_sql(
            "select type, level from events where type like 'risk.%' order by id"
        ).fetchall()
        audit = conn.exec_driver_sql(
            "select scope, paused, reason, updated_by from runtime_pauses order by scope"
        ).fetchall()
    assert [row[0] for row in rows] == ["risk.paused", "risk.paused", "risk.resumed"]
    assert "collect" in [row[0] for row in audit]
    assert "execute" in [row[0] for row in audit]


def test_risk_api_status_and_resume_confirmation(client: TestClient) -> None:
    headers = _auth_headers()

    status = client.get("/api/v3/risk/status", headers=headers)
    assert status.status_code == 200
    body = status.json()
    assert body["status"] == "ok"
    assert [item["scope"] for item in body["risk"]["scopes"]] == ["collect", "evaluate", "execute"]
    assert body["risk"]["any_paused"] is False

    no_reason = client.post(
        "/api/v3/risk/pause",
        headers=headers,
        json={"changes": [{"scope": "collect", "paused": True}], "reason": ""},
    )
    assert no_reason.status_code == 400
    assert "原因" in no_reason.json()["detail"]

    paused = client.post(
        "/api/v3/risk/pause",
        headers=headers,
        json={"changes": [{"scope": "collect", "paused": True}], "reason": "手动排查"},
    )
    assert paused.status_code == 200
    assert paused.json()["status"] == "applied"
    assert "collect" in paused.json()["risk"]["paused_scopes"]

    # 恢复没有 confirm：返回 confirmation_required，且不写库
    required = client.post(
        "/api/v3/risk/pause",
        headers=headers,
        json={"changes": [{"scope": "collect", "paused": False}], "reason": "恢复"},
    )
    assert required.status_code == 200
    assert required.json()["status"] == "confirmation_required"
    assert required.json()["requires_confirmation"] is True
    assert "collect" in required.json()["risk"]["paused_scopes"]

    resumed = client.post(
        "/api/v3/risk/pause",
        headers=headers,
        json={
            "changes": [{"scope": "collect", "paused": False}],
            "reason": "恢复",
            "confirm": True,
        },
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "applied"
    assert resumed.json()["risk"]["any_paused"] is False


def test_risk_api_rejects_duplicate_scope(client: TestClient) -> None:
    response = client.post(
        "/api/v3/risk/pause",
        headers=_auth_headers(),
        json={
            "changes": [
                {"scope": "collect", "paused": True},
                {"scope": "collect", "paused": False},
            ],
            "reason": "重复",
        },
    )
    assert response.status_code == 400
    assert "重复" in response.json()["detail"]


def test_batch_trigger_blocked_when_collect_paused(client: TestClient) -> None:
    """FR-05：全局采集暂停时，手动批量采集也必须 409，不能绕过安全阀。"""
    headers = _auth_headers()
    paused = client.post(
        "/api/v3/risk/pause",
        headers=headers,
        json={"changes": [{"scope": "collect", "paused": True}], "reason": "批量采集验证"},
    )
    assert paused.status_code == 200

    triggered = client.post("/api/batch-refresh/trigger", headers=headers)
    assert triggered.status_code == 409
    assert "全局采集已暂停" in triggered.json()["detail"]


def test_control_task_resume_keeps_paused_when_global_pause(tmp_repo: Repository, monkeypatch) -> None:
    """FR-05：全局采集暂停时 resume 必须在写库前 400，DB 保持 paused。"""
    test_settings = Settings(web_token=_TEST_TOKEN)

    def _fake_settings():
        return test_settings

    monkeypatch.setattr("xianyu_hunter.config.get_settings", _fake_settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", _fake_settings, raising=False)

    guard = RiskGuard(repo=tmp_repo)
    guard.apply([PauseChange("collect", True)], "测试暂停")
    scheduler = TaskScheduler()
    scheduler.set_risk_guard(guard)

    class _FakeContainer:
        def __init__(self):
            self.repo = tmp_repo
            self.collector = object()
            self.scheduler = scheduler

    fake = _FakeContainer()
    app.dependency_overrides[get_container] = lambda: fake
    try:
        tmp_repo.upsert_task(
            {"id": "t-risk-control", "name": "resume 验证", "keyword": "测试", "status": "paused"}
        )
        response = TestClient(app, raise_server_exceptions=False).post(
            "/api/tasks/t-risk-control/control",
            params={"action": "resume"},
            headers=_auth_headers(),
        )
        assert response.status_code == 400
        assert "全局采集已暂停" in response.json()["detail"]
        assert tmp_repo.get_task("t-risk-control")["status"] == "paused"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_scheduler_blocks_start_when_collect_paused(tmp_repo: Repository) -> None:
    guard = RiskGuard(repo=tmp_repo)
    guard.apply([PauseChange("collect", True)], "测试暂停")
    scheduler = TaskScheduler()
    scheduler.set_risk_guard(guard)

    class _Worker:
        async def run_once(self):
            return None

    task = Task(
        id="t-risk-start",
        name="暂停启动测试",
        keyword="测试",
        mode=TaskMode.NOTIFY_ONLY,
        status=TaskStatus.PAUSED,
    )
    await scheduler.register(task, _Worker())  # type: ignore[arg-type]
    with pytest.raises(ResumeBlockedError, match="全局采集已暂停"):
        scheduler.start(task.id)


@pytest.mark.asyncio
async def test_buyer_blocks_new_buy_when_execute_paused(tmp_repo: Repository) -> None:
    guard = RiskGuard(repo=tmp_repo)
    guard.apply([PauseChange("execute", True)], "测试暂停执行")
    buyer = Buyer(browser=None, repository=tmp_repo, risk_guard=guard)

    result = await buyer.buy(task_id="t-risk-buy", item_id="item-1", expected_price=100.0)
    assert result.outcome.value == "failed"
    assert "全局执行已暂停" in (result.error or "")

    with tmp_repo.engine.connect() as conn:
        count = conn.exec_driver_sql(
            "select count(*) from orders where item_id='item-1'"
        ).scalar_one()
    assert count == 0


def test_worker_phase_helper_uses_each_scope(tmp_repo: Repository) -> None:
    guard = RiskGuard(repo=tmp_repo)
    guard.apply([PauseChange("evaluate", True)], "只停评估")
    worker = TaskWorker.__new__(TaskWorker)  # 只测 helper，不启动完整流水线
    worker.task = Task(
        id="t-risk-worker",
        name="worker helper",
        keyword="测试",
        mode=TaskMode.NOTIFY_ONLY,
        status=TaskStatus.RUNNING,
    )
    worker.risk_guard = guard
    assert worker._global_phase_paused("evaluate") is True
    assert worker._global_phase_paused("collect") is False
    assert worker._global_phase_paused("execute") is False
