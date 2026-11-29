"""通知摘要与免打扰策略引擎测试（FR-24）

覆盖：
- 同一事件同窗口只入队一条；不同事件分别计数；
- 免打扰期间不提前发摘要，结束后合并成一条；
- 摘要含每类事件深链并进入通知/行动中心；
- 每日摘要时间闸门；
- 可配置穿透级别/事件；
- NotifierHub 把 suppressed 事件交给摘要服务。
"""
from __future__ import annotations

import asyncio
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from xianyu_hunter.domain.events import Event, EventType
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.infra.yaml_config import QuietHoursConfig
from xianyu_hunter.modules.notifier.hub import NotifierHub
from xianyu_hunter.modules.notifier.quiet_hours import should_bypass
from xianyu_hunter.web.services.notification_digest import NotificationDigestService


def _quiet_cfg(**overrides) -> QuietHoursConfig:
    values = {
        "enabled": True,
        "start": "22:00",
        "end": "07:00",
        "critical_only": True,
        "digest_enabled": True,
        "digest_interval": "hour",
        "digest_time": "09:00",
    }
    values.update(overrides)
    return QuietHoursConfig(**values)


@pytest.fixture
def repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        item = Repository(str(Path(d) / "digest.db"))
        yield item
        item.engine.dispose()


def _event(item_id: str = "item-1", **kwargs) -> Event:
    payload = {"item_title": "测试商品", "new_price": 99, "message": "降了 10%"}
    payload.update(kwargs.pop("payload", {}))
    return Event(
        type=EventType.PRICE_DROPPED,
        item_id=item_id,
        payload=payload,
        user_id=kwargs.pop("user_id", "u1"),
        **kwargs,
    )


def test_same_event_in_window_dedupes_and_flush_after_quiet(repo: Repository) -> None:
    cfg = _quiet_cfg()
    svc = NotificationDigestService(repo, config_provider=lambda: cfg)
    at = datetime(2026, 11, 29, 23, 45, tzinfo=timezone.utc)

    assert svc.record_suppressed(_event(), now=at) is True
    # 同一事件重试：count 累加，但条目仍只有一条
    assert svc.record_suppressed(_event(), now=at) is True
    pending = svc.pending("u1")
    assert pending["pending_count"] == 2
    assert pending["item_count"] == 1

    # 免打扰仍在生效：不提前送达
    assert svc.flush_due("u1", now=at) == []

    summaries = svc.flush_due("u1", now=datetime(2026, 11, 30, 7, 30, tzinfo=timezone.utc))
    assert len(summaries) == 1
    summary = summaries[0]
    assert summary.type == EventType.NOTIFY_SENT
    assert summary.payload["digest"] is True
    assert "2 条" in summary.payload["title"]
    assert "/items?focus=item-1" in summary.payload["message"]

    notes = repo.list_notifications(user_id="u1")
    assert len(notes) == 1
    assert notes[0]["link"] == "/inbox?priority=digest"
    assert notes[0]["category"] == "system"
    assert svc.pending("u1")["pending_count"] == 0

    # 重复收口：不生成第二条摘要
    assert svc.flush_due("u1", now=datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)) == []
    assert len(repo.list_notifications(user_id="u1")) == 1


def test_daily_digest_waits_for_digest_time(repo: Repository) -> None:
    cfg = _quiet_cfg(digest_interval="day", digest_time="09:00")
    svc = NotificationDigestService(repo, config_provider=lambda: cfg)
    svc.record_suppressed(_event(item_id="item-daily"), now=datetime(2026, 11, 29, 23, 30, tzinfo=timezone.utc))

    assert svc.flush_due("u1", now=datetime(2026, 11, 30, 8, 59, tzinfo=timezone.utc)) == []
    summaries = svc.flush_due("u1", now=datetime(2026, 11, 30, 9, 1, tzinfo=timezone.utc))
    assert len(summaries) == 1
    assert "每日" in summaries[0].payload["title"] or "每天" in summaries[0].payload["title"]


def test_bypass_rules_are_configurable() -> None:
    cfg = _quiet_cfg(bypass_severities=["critical"], bypass_events=["price.dropped"])
    assert should_bypass(cfg, severity="critical", event_type="task.error") is True
    assert should_bypass(cfg, severity="important", event_type="price.dropped") is True
    assert should_bypass(cfg, severity="important", event_type="eval.passed") is False

    loose = _quiet_cfg(critical_only=False)
    assert should_bypass(loose, severity="info", event_type="task.started") is True

    extended = _quiet_cfg(bypass_severities=["critical", "important"])
    assert should_bypass(extended, severity="important", event_type="eval.passed") is True


def test_hub_suppressed_event_goes_into_digest(repo: Repository, monkeypatch) -> None:
    cfg = _quiet_cfg()
    svc = NotificationDigestService(repo, config_provider=lambda: cfg)
    hub = NotifierHub(channels=[], quiet_hours=cfg, repo=repo)
    hub.set_digest_service(svc)

    # 固定为免打扰内，避免测试依赖机器当前时间
    monkeypatch.setattr("xianyu_hunter.modules.notifier.hub.is_quiet_now", lambda *_a, **_k: True)

    async def _run() -> None:
        result = await hub.send(_event(user_id="u-hub"))
        assert result[0].channel == "quiet_suppressed"
        assert svc.pending("u-hub")["pending_count"] == 1

        # critical 事件按默认规则穿透，不进摘要
        critical = _event(user_id="u-hub")
        critical.type = EventType.TASK_ERROR
        critical.severity = "critical"
        await hub.send(critical)
        assert svc.pending("u-hub")["pending_count"] == 1

    asyncio.run(_run())


def test_summary_message_has_action_links(repo: Repository) -> None:
    cfg = _quiet_cfg()
    svc = NotificationDigestService(repo, config_provider=lambda: cfg)
    svc.record_suppressed(_event(item_id="item-a"), now=datetime(2026, 11, 29, 23, 45, tzinfo=timezone.utc))
    svc.record_suppressed(_event(item_id="item-b", payload={"item_title": "另一个商品"}),
                          now=datetime(2026, 11, 29, 23, 46, tzinfo=timezone.utc))

    summaries = svc.flush_due("u1", now=datetime(2026, 11, 30, 7, 30, tzinfo=timezone.utc))
    assert len(summaries) == 1
    message = summaries[0].payload["message"]
    assert message.count("/items?focus=") == 2
    assert "完整摘要入口" in message
