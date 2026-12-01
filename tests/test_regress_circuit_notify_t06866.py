"""T06866 回归：熔断触发点主动推送 events + 通知中心（FR-17 派生）

修复前：三处熔断/全局暂停触发点里，WAFGuard 达阈只有 logger.warning、
批量刷新熔断只有 logger.error + 历史表终态、RiskGuard 只写 events 审计——
用户不开反爬页/历史页就不知道系统已经停了。

本文件钉住：
1. WAFGuard.on_trip 只在「未暂停→触发」跃迁回调一次，回调异常不打断采集；
2. push_circuit_alert 双写形态（events warning + 通知中心 warn）、
   system 分类、/anticrawl 深链、dedup_key 命中只刷新不堆积、repo 故障静默降级；
3. RiskGuard.apply 暂停方向补推通知、恢复方向不推；
4. 批量刷新熔断达阈推、未达阈不推。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from sqlalchemy import text


def _repo(tmp_path):
    from xianyu_hunter.infra.repository import Repository

    return Repository(db_path=str(tmp_path / "circuit_notify.db"))


def _events(repo):
    with repo.engine.connect() as conn:
        return [
            dict(r._mapping)
            for r in conn.execute(text(
                "SELECT type, stage, level, message, payload FROM events ORDER BY id"
            ))
        ]


# ============== WAFGuard.on_trip ==============
def test_waf_on_trip_fires_once_per_transition():
    from xianyu_hunter.modules.anti_detect import WAFDecision, WAFGuard

    trips: list[int] = []
    guard = WAFGuard(threshold=3, window_sec=3600)
    guard.on_trip = lambda g: trips.append(g.current_failure_count)

    assert guard.record_failure() == WAFDecision.CONTINUE
    assert guard.record_failure() == WAFDecision.CONTINUE
    assert trips == []
    assert guard.record_failure() == WAFDecision.PAUSE_ALL
    assert trips == [3]
    # 暂停态内继续失败：决策不变、不再重复回调（通知不轰炸的前提）
    assert guard.record_failure() == WAFDecision.PAUSE_ALL
    assert trips == [3]
    # 成功清零 → 再达阈 → 视为新一轮熔断，重新回调
    guard.record_success()
    for _ in range(2):
        guard.record_failure()
    assert trips == [3]
    guard.record_failure()
    assert trips == [3, 3]


def test_waf_on_trip_exception_does_not_break_decision():
    from xianyu_hunter.modules.anti_detect import WAFDecision, WAFGuard

    def boom(_g):
        raise RuntimeError("通知服务炸了")

    guard = WAFGuard(threshold=1, window_sec=60)
    guard.on_trip = boom
    assert guard.record_failure() == WAFDecision.PAUSE_ALL
    assert guard.is_paused()


# ============== push_circuit_alert ==============
def test_push_circuit_alert_writes_event_and_notification(tmp_path):
    from xianyu_hunter.web.services.circuit_alert import push_circuit_alert

    repo = _repo(tmp_path)
    push_circuit_alert(
        repo,
        event_type="waf.triggered",
        stage="waf",
        title="风控熔断触发：采集已全局暂停",
        message="触发源：反爬 WAF 熔断器。影响：采集全局暂停。",
        dedup_key="waf_trip:20261201_08",
        payload={"failures": 3, "threshold": 3},
    )
    evs = _events(repo)
    assert len(evs) == 1
    assert evs[0]["type"] == "waf.triggered"
    assert evs[0]["stage"] == "waf"
    assert evs[0]["level"] == "warning"
    assert json.loads(evs[0]["payload"])["threshold"] == 3

    rows = repo.list_notifications(status=None, limit=10)
    assert len(rows) == 1
    n = rows[0]
    assert n["level"] == "warn"
    assert n["category"] == "system"
    assert n["link"] == "/anticrawl"
    assert "触发源" in n["message"]

    # 同 dedup_key 重复触发：只刷新不堆积（8 通道去重口径）
    push_circuit_alert(
        repo,
        event_type="waf.triggered",
        stage="waf",
        title="风控熔断触发：采集已全局暂停",
        message="第二轮失败",
        dedup_key="waf_trip:20261201_08",
    )
    assert len(repo.list_notifications(status=None, limit=10)) == 1
    assert repo.list_notifications(status=None, limit=10)[0]["message"] == "第二轮失败"


def test_push_circuit_alert_never_raises(tmp_path):
    """repo 两处写库都故障时静默降级为日志，绝不打断采集/熔断主流程"""
    from xianyu_hunter.web.services.circuit_alert import push_circuit_alert

    class _BadRepo:
        def save_event(self, event):
            raise OSError("db locked")

        def add_notification(self, **kw):
            raise OSError("db locked")

    push_circuit_alert(
        _BadRepo(),
        event_type="task.error",
        stage="batch_refresh",
        title="t",
        message="m",
        dedup_key="k",
    )


def test_push_circuit_alert_notification_survives_event_failure(tmp_path):
    """events 写失败不应连带吞掉通知中心推送（两写独立 try）"""
    from xianyu_hunter.web.services.circuit_alert import push_circuit_alert

    class _HalfBadRepo:
        def __init__(self, repo):
            self._repo = repo

        def save_event(self, event):
            raise OSError("events 表写坏")

        def add_notification(self, **kw):
            return self._repo.add_notification(**kw)

    repo = _repo(tmp_path)
    push_circuit_alert(
        _HalfBadRepo(repo),
        event_type="waf.triggered",
        stage="waf",
        title="通知仍要到位",
        message="m",
        dedup_key="k1",
    )
    rows = repo.list_notifications(status=None, limit=10)
    assert [r["title"] for r in rows] == ["通知仍要到位"]


# ============== 接线锚点 ==============
def test_container_wires_waf_on_trip():
    """WAF 熔断回调在 container 构建期接线（浏览器分支内），断链即红灯"""
    from pathlib import Path

    src = Path("backend/xianyu_hunter/container.py").read_text(encoding="utf-8")
    assert "antidetect.waf.on_trip = _waf_trip_alert" in src
    assert "push_circuit_alert" in src


# ============== RiskGuard.apply ==============
def test_risk_guard_pause_pushes_notification_resume_does_not(tmp_path):
    from xianyu_hunter.modules.risk_guard import RiskGuard

    repo = _repo(tmp_path)
    guard = RiskGuard(repo=repo)

    guard.apply([("collect", True)], reason="上游接口异常排查", by="tester")
    rows = repo.list_notifications(status=None, limit=10)
    assert len(rows) == 1
    n = rows[0]
    assert n["category"] == "system"
    assert n["level"] == "warn"
    assert n["dedup_key"].startswith("risk_pause:collect:")
    assert "上游接口异常排查" in n["message"]
    assert n["link"] == "/anticrawl"
    # events 审计保持既有行为
    assert [e["type"] for e in _events(repo)] == ["risk.paused"]

    guard.apply([("collect", False)], reason="排查完成", by="tester")
    # 恢复方向不再新增通知（解除动作不是告警）
    assert len(repo.list_notifications(status=None, limit=10)) == 1
    assert [e["type"] for e in _events(repo)] == ["risk.paused", "risk.resumed"]

    # 同 scope 同小时重复暂停：dedup 命中，只刷新不堆积
    guard.apply([("collect", True)], reason="再次暂停", by="tester")
    assert len(repo.list_notifications(status=None, limit=10)) == 1


# ============== 批量刷新熔断 ==============
def _scheduler(tmp_path, threshold: int = 3):
    from xianyu_hunter.modules.batch_refresh_scheduler import (
        _BatchCounters,
        BatchRefreshScheduler,
    )

    repo = _repo(tmp_path)
    container = SimpleNamespace(repo=repo, risk_guard=None)
    sched = BatchRefreshScheduler(container, config=SimpleNamespace(), fail_pause_threshold=threshold)
    return repo, sched, _BatchCounters


def test_batch_circuit_trips_push_event_and_notification(tmp_path):
    repo, sched, Counters = _scheduler(tmp_path, threshold=3)
    counters = Counters()
    for i in range(2):
        broke = sched._handle_item_failure(
            RuntimeError("boom"), 7, f"item{i}", counters, total_items=10
        )
        assert broke is False
    assert _events(repo) == []
    assert repo.list_notifications(status=None, limit=10) == []

    broke = sched._handle_item_failure(
        RuntimeError("boom"), 7, "item2", counters, total_items=10
    )
    assert broke is True
    assert counters.circuit_broken is True

    evs = _events(repo)
    assert len(evs) == 1
    assert evs[0]["type"] == "task.error"
    assert evs[0]["stage"] == "batch_refresh"
    assert evs[0]["level"] == "warning"
    payload = json.loads(evs[0]["payload"])
    assert payload["threshold"] == 3 and payload["task_id"] == 7

    rows = repo.list_notifications(status=None, limit=10)
    assert len(rows) == 1
    assert rows[0]["category"] == "system"
    assert rows[0]["dedup_key"].startswith("batch_refresh_circuit:7:")
    assert rows[0]["link"] == "/anticrawl"
    assert "连续失败" in rows[0]["message"]
