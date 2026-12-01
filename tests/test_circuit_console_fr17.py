"""FR-17 熔断控制台与解除流程（T06794）

覆盖：
1. 五类熔断源聚合（consecutive_failures/captcha_block/abnormal_login/task_failure_threshold/global_pause）；
2. 触发后 affected_scopes 汇总，未触发时 overall=closed；
3. release 需原因 + confirm 双闸：未 confirm → confirmation_required、无 reason → 400；
4. release 后自动进入 ramp 阶段（current_rate_factor<1，ramp_status 有剩余秒）；
5. consecutive_failures 释放调用 WAFGuard.reset()、global_pause 走 RiskGuard.apply 撤销；
6. 全过程审计：release 落 circuit_console.release 事件，history 可回放；
7. AntiDetect.throttle 在 ramp 期拉长 interval。
"""
from __future__ import annotations

import asyncio
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import (
    BatchRefreshHistoryRow, EventRow, UserRow, _utcnow,
)
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules import circuit_console
from xianyu_hunter.modules.anti_detect import AntiDetect
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-fr17"


@pytest.fixture(autouse=True)
def _reset_ramp():
    circuit_console.reset_ramp()
    yield
    circuit_console.reset_ramp()


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "test.db"))
        yield repo
        repo.engine.dispose()


class _FakeWAF:
    def __init__(self, threshold=3, window_sec=3600):
        self.threshold = threshold
        self.window_sec = window_sec
        self._paused = False
        self._count = 0
        self.reset_calls = 0

    def is_paused(self) -> bool:
        return self._paused

    @property
    def current_failure_count(self) -> int:
        return self._count

    def trigger(self, count: int) -> None:
        self._paused = True
        self._count = count

    def reset(self) -> None:
        self.reset_calls += 1
        self._paused = False
        self._count = 0


class _FakeRiskGuard:
    def __init__(self, paused_scopes=()):
        self._paused = list(paused_scopes)
        self.apply_calls: list = []

    def status(self):
        return {
            "any_paused": bool(self._paused),
            "paused_scopes": list(self._paused),
            "scopes": [],
            "summary": "fake",
            "revision": 0,
            "generated_at": _utcnow().isoformat(),
        }

    def apply(self, changes, reason, by="manual"):
        self.apply_calls.append((changes, reason, by))
        for ch in changes:
            scope = ch["scope"] if isinstance(ch, dict) else ch.scope
            paused = ch["paused"] if isinstance(ch, dict) else ch.paused
            if paused and scope not in self._paused:
                self._paused.append(scope)
            elif not paused and scope in self._paused:
                self._paused.remove(scope)
        return {"status": self.status(), "changes": changes, "audit_entries": len(changes)}


def _seed_user(repo, user_id, status="active"):
    with repo.engine.begin() as conn:
        conn.execute(insert(UserRow).values(
            user_id=user_id, nickname=user_id, custom_alias="", status=status,
            last_active_at=_utcnow(), last_login_at=_utcnow(),
        ))


def _seed_event(repo, etype, level="error", user_id="u1", message="m"):
    repo.save_event({
        "type": etype, "stage": "misc", "level": level,
        "user_id": user_id, "message": message,
    })


def _seed_failed_batch_run(repo, task_id: int, failures=4, minutes_ago=1):
    completed = _utcnow() - timedelta(minutes=minutes_ago)
    with repo.engine.begin() as conn:
        conn.execute(insert(BatchRefreshHistoryRow).values(
            task_id=task_id, trigger_source="manual",
            status="failed", consecutive_failures=failures,
            total=10, success=6, failed=4, skipped=0,
            started_at=completed - timedelta(seconds=30),
            completed_at=completed,
            user_id="default",
        ))


# ---------------------------------------------------------------------------
# 快照
# ---------------------------------------------------------------------------

def test_snapshot_all_clear_overall_closed(tmp_repo):
    _seed_user(tmp_repo, "u1", "active")
    waf = _FakeWAF()
    rg = _FakeRiskGuard(paused_scopes=[])
    snap = circuit_console.collect_snapshot(tmp_repo, waf_guard=waf, risk_guard=rg)
    assert snap["overall"] == "closed"
    assert snap["triggered_count"] == 0
    assert snap["affected_scopes"] == []
    assert snap["ramp"]["in_ramp"] is False
    assert snap["ramp"]["rate_factor"] == 1.0
    keys = [s["key"] for s in snap["sources"]]
    assert keys == list(circuit_console.SOURCES)


def test_snapshot_waf_triggers_collect_evaluate_scope(tmp_repo):
    waf = _FakeWAF(threshold=3, window_sec=60)
    waf.trigger(count=3)
    rg = _FakeRiskGuard(paused_scopes=[])
    snap = circuit_console.collect_snapshot(tmp_repo, waf_guard=waf, risk_guard=rg)
    waf_source = next(s for s in snap["sources"] if s["key"] == "consecutive_failures")
    assert waf_source["triggered"] is True
    assert waf_source["detail"]["failure_count"] == 3
    assert waf_source["detail"]["threshold"] == 3
    assert snap["overall"] == "open"
    assert "collect" in snap["affected_scopes"] and "evaluate" in snap["affected_scopes"]


def test_snapshot_captcha_abnormal_login_task_failure_all_visible(tmp_repo):
    _seed_user(tmp_repo, "uA", status="expired")
    _seed_user(tmp_repo, "uB", status="disabled")
    _seed_event(tmp_repo, "captcha.blocked", level="error", message="滑块")
    _seed_event(tmp_repo, "waf.blocked", level="error", message="WAF")
    _seed_failed_batch_run(tmp_repo, task_id=77, failures=4)
    waf = _FakeWAF()
    rg = _FakeRiskGuard(paused_scopes=[])
    snap = circuit_console.collect_snapshot(
        tmp_repo, waf_guard=waf, risk_guard=rg, task_failure_threshold=3,
    )
    triggered = {s["key"]: s for s in snap["sources"] if s["triggered"]}
    assert "captcha_block" in triggered
    assert "abnormal_login" in triggered
    assert "task_failure_threshold" in triggered
    assert set(triggered["abnormal_login"]["affected_user_ids"]) == {"uA", "uB"}
    assert triggered["task_failure_threshold"]["affected_task_ids"] == ["77"]


def test_snapshot_global_pause_from_risk_guard(tmp_repo):
    waf = _FakeWAF()
    rg = _FakeRiskGuard(paused_scopes=["execute"])
    snap = circuit_console.collect_snapshot(tmp_repo, waf_guard=waf, risk_guard=rg)
    gp = next(s for s in snap["sources"] if s["key"] == "global_pause")
    assert gp["triggered"] is True and gp["scopes"] == ["execute"]
    assert "execute" in snap["affected_scopes"]


# ---------------------------------------------------------------------------
# 释放
# ---------------------------------------------------------------------------

def test_release_requires_reason(tmp_repo):
    waf = _FakeWAF()
    waf.trigger(3)
    with pytest.raises(circuit_console.ReleaseError) as ei:
        circuit_console.release(tmp_repo, "consecutive_failures", "", confirm=True, waf_guard=waf)
    assert "原因" in str(ei.value)


def test_release_requires_confirm_returns_confirmation_required(tmp_repo):
    waf = _FakeWAF()
    waf.trigger(3)
    res = circuit_console.release(
        tmp_repo, "consecutive_failures", "已人工检查", confirm=False, waf_guard=waf,
    )
    assert res["status"] == "confirmation_required"
    assert res["requires_confirmation"] is True
    assert res["audit_entries"] == 0
    assert waf.reset_calls == 0
    # 未 confirm 不进入 ramp
    assert circuit_console.ramp_status()["in_ramp"] is False


def test_release_waf_resets_and_enters_ramp(tmp_repo):
    waf = _FakeWAF()
    waf.trigger(3)
    res = circuit_console.release(
        tmp_repo, "consecutive_failures", "已处理风控", confirm=True,
        waf_guard=waf, ramp_seconds=60,
    )
    assert res["status"] == "released"
    assert waf.reset_calls == 1
    assert res["ramp"]["in_ramp"] is True
    assert res["ramp"]["rate_factor"] < 1.0
    assert res["ramp"]["rate_factor"] >= circuit_console.RAMP_FACTOR_START
    # 事件表有审计
    with tmp_repo.engine.connect() as conn:
        rows = conn.execute(
            EventRow.__table__.select().where(EventRow.type == circuit_console.CB_EVENT_TYPE)
        ).mappings().all()
    assert len(rows) == 1
    assert "已处理风控" in rows[0]["payload"]


def test_release_global_pause_calls_risk_guard_apply(tmp_repo):
    rg = _FakeRiskGuard(paused_scopes=["collect", "execute"])
    res = circuit_console.release(
        tmp_repo, "global_pause", "已排查完成", confirm=True,
        risk_guard=rg, ramp_seconds=30,
    )
    assert res["status"] == "released"
    assert len(rg.apply_calls) == 1
    changes, reason, _by = rg.apply_calls[0]
    assert {c["scope"] for c in changes} == {"collect", "execute"}
    assert all(c["paused"] is False for c in changes)
    assert "熔断解除" in reason
    assert rg._paused == []


def test_release_task_failure_cleans_batch_failures(tmp_repo):
    _seed_failed_batch_run(tmp_repo, task_id=99, failures=5)
    res = circuit_console.release(
        tmp_repo, "task_failure_threshold", "浏览器已恢复", confirm=True, ramp_seconds=30,
    )
    assert res["status"] == "released"
    from sqlalchemy import text as sa_text
    with tmp_repo.engine.connect() as conn:
        row = conn.execute(sa_text(
            "SELECT consecutive_failures FROM batch_refresh_history WHERE task_id=99"
        )).mappings().first()
    assert row is not None and row["consecutive_failures"] == 0


def test_release_captcha_abnormal_login_ack_only(tmp_repo):
    _seed_event(tmp_repo, "captcha.blocked", level="error")
    _seed_user(tmp_repo, "uX", "expired")
    res1 = circuit_console.release(
        tmp_repo, "captcha_block", "已过验证码窗口", confirm=True, ramp_seconds=15,
    )
    res2 = circuit_console.release(
        tmp_repo, "abnormal_login", "已重新登录", confirm=True, ramp_seconds=15,
    )
    assert res1["actions"] == ["ack_only"]
    assert res2["actions"] == ["ack_only"]


def test_release_unknown_source_rejected(tmp_repo):
    with pytest.raises(circuit_console.ReleaseError):
        circuit_console.release(tmp_repo, "not_a_source", "x", confirm=True)


# ---------------------------------------------------------------------------
# Ramp 与 throttle
# ---------------------------------------------------------------------------

def test_rate_factor_progression(tmp_repo):
    circuit_console.start_ramp(seconds=10)
    first = circuit_console.current_rate_factor()
    assert circuit_console.RAMP_FACTOR_START <= first < 1.0
    st = circuit_console.ramp_status()
    assert st["in_ramp"] is True and st["remaining_sec"] > 0
    # 到期后回到全速（用 circuit_console 内部 naive UTC 保持一致）
    with circuit_console._ramp_lock:
        circuit_console._ramp_until = circuit_console._utcnow() - timedelta(seconds=1)
    assert circuit_console.current_rate_factor() == 1.0
    assert circuit_console.ramp_status()["in_ramp"] is False


def test_throttle_extends_interval_during_ramp():
    """降速期内 AntiDetect.throttle 实际间隔被拉长（factor=0.3 → interval≈×3.3）"""
    cfg = type("C", (), {"qps": 10.0, "min_delay_ms": 0, "max_delay_ms": 0,
                          "fail_pause_threshold": 3, "fail_window_sec": 60})()
    ad = AntiDetect(cfg)

    async def _run():
        # 全速基线：QPS=10 → interval=0.1s
        circuit_console.reset_ramp()
        ad._last_action_at = time.monotonic()
        t0 = time.monotonic()
        await ad.throttle()
        normal = time.monotonic() - t0
        # 降速：把 _ramp_until 设在刚过 60%（factor≈0.72），interval 约 0.14s
        with circuit_console._ramp_lock:
            circuit_console._ramp_seconds = 10.0
            circuit_console._ramp_until = circuit_console._utcnow() + timedelta(seconds=9)
        ad._last_action_at = time.monotonic()
        t1 = time.monotonic()
        await ad.throttle()
        slowed = time.monotonic() - t1
        circuit_console.reset_ramp()
        return normal, slowed

    normal, slowed = asyncio.run(_run())
    assert slowed > normal, f"slow={slowed:.3f} normal={normal:.3f}"


# ---------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------

def test_history_returns_release_events(tmp_repo):
    waf = _FakeWAF()
    waf.trigger(3)
    circuit_console.release(
        tmp_repo, "consecutive_failures", "人工介入完成", confirm=True,
        waf_guard=waf, ramp_seconds=20,
    )
    items = circuit_console.history(tmp_repo, limit=10)
    assert len(items) >= 1
    assert items[0]["source"] == "consecutive_failures"
    assert "人工介入完成" in items[0]["reason"]
    assert "waf.reset" in items[0]["actions"]


# ---------------------------------------------------------------------------
# 端点
# ---------------------------------------------------------------------------

@pytest.fixture
def client(tmp_repo, monkeypatch):
    test_settings = Settings(web_token=_TEST_TOKEN)
    monkeypatch.setattr("xianyu_hunter.config.get_settings", lambda: test_settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", lambda: test_settings, raising=False)

    waf = _FakeWAF()

    class _FakeContainer:
        def __init__(self, repo):
            self.repo = repo
            self.waf_guard = waf
            self.event_bus = None
            self.risk_guard = _FakeRiskGuard(paused_scopes=["collect"])

    app.dependency_overrides[get_container] = lambda: _FakeContainer(tmp_repo)
    # 屏蔽 orch 单例探测，避免真启动
    monkeypatch.setattr("xianyu_hunter.web.routes.api_circuit._resolve_waf", lambda c: c.waf_guard)
    yield TestClient(app, raise_server_exceptions=False), waf
    app.dependency_overrides.clear()


def _headers():
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


def test_endpoint_status_returns_snapshot(client):
    c, waf = client
    waf.trigger(3)
    resp = c.get("/api/v3/circuit/status", headers=_headers())
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ok"
    keys = {s["key"] for s in body["circuit"]["sources"]}
    assert keys == set(circuit_console.SOURCES)
    triggered = {s["key"] for s in body["circuit"]["sources"] if s["triggered"]}
    assert "consecutive_failures" in triggered and "global_pause" in triggered


def test_endpoint_release_requires_confirm_flow(client):
    c, waf = client
    waf.trigger(3)
    r1 = c.post(
        "/api/v3/circuit/release",
        json={"source": "consecutive_failures", "reason": "已处理", "confirm": False},
        headers=_headers(),
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "confirmation_required"
    assert waf.reset_calls == 0

    r2 = c.post(
        "/api/v3/circuit/release",
        json={"source": "consecutive_failures", "reason": "已处理", "confirm": True},
        headers=_headers(),
    )
    assert r2.status_code == 200
    body = r2.json()
    assert body["status"] == "released"
    assert waf.reset_calls == 1
    assert body["ramp"]["in_ramp"] is True


def test_endpoint_release_missing_reason_400(client):
    c, _ = client
    resp = c.post(
        "/api/v3/circuit/release",
        json={"source": "consecutive_failures", "reason": "", "confirm": True},
        headers=_headers(),
    )
    assert resp.status_code == 400
    assert "原因" in resp.json()["detail"]


def test_endpoint_history_lists_releases(client):
    c, waf = client
    waf.trigger(3)
    c.post(
        "/api/v3/circuit/release",
        json={"source": "consecutive_failures", "reason": "已处理", "confirm": True},
        headers=_headers(),
    )
    resp = c.get("/api/v3/circuit/history?limit=5", headers=_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] >= 1
    assert data["items"][0]["source"] == "consecutive_failures"
