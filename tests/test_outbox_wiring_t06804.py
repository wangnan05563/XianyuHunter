# tests/test_outbox_wiring_t06804.py
"""T06804 补充：Outbox 真实接线（入队先于外发 / 崩溃补发 / 重投重入队防护）"""
import json
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from xianyu_hunter.domain.events import Event, EventType
from xianyu_hunter.infra.db_models import NotificationOutboxRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.notifier.hub import NotifierHub, _event_from_outbox_payload, _outbox_payload
from xianyu_hunter.modules.notifier.models import NotifyResult
from xianyu_hunter.modules.notifier.outbox import OutboxService


class FakeNotifier:
    """记录发送次数并按需失败的最小渠道替身"""

    def __init__(self, fail_times: int = 0):
        self.fail_times = fail_times
        self.sent_events: list[Event] = []

    async def send(self, event: Event) -> NotifyResult:
        self.sent_events.append(event)
        if self.fail_times > 0:
            self.fail_times -= 1
            return NotifyResult(success=False, channel="fake", error="boom")
        return NotifyResult(success=True, channel="fake")


@pytest.fixture
def repo(tmp_path) -> Repository:
    r = Repository(str(tmp_path / "wiring.db"))
    yield r
    r.engine.dispose()


@pytest.fixture
def outbox(repo: Repository) -> OutboxService:
    return OutboxService(repo.engine, max_attempts=4, backoff_base_s=0.001)


def _hub_with(outbox: OutboxService, notifier: FakeNotifier) -> NotifierHub:
    hub = NotifierHub(channels=[])
    # 直接挂 outbox：不启动后台线程（线程只在真实运行形态里跑）
    hub.set_outbox(outbox)
    hub._notifiers = [notifier]
    return hub


def _rows(repo: Repository) -> list[NotificationOutboxRow]:
    with repo.engine.connect() as conn:
        return conn.execute(select(NotificationOutboxRow)).all()


def _dispatch(hub: NotifierHub, event: Event):
    return asyncio.run(hub._dispatch(event))


def test_dispatch_enqueues_before_send_and_marks_sent(repo, outbox):
    notifier = FakeNotifier()
    hub = _hub_with(outbox, notifier)
    event = Event(type=EventType.EVAL_PASSED, task_id="t1", item_id="i1",
                  payload={"title": "九成新键盘", "price": 700.0}, user_id="default")

    results = _dispatch(hub, event)

    assert len(results) == 1 and results[0].success
    rows = _rows(repo)
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "sent" and row.attempts == 1
    stored = json.loads(row.payload_json)
    # 正文必须进 outbox，否则崩溃后无法补发有内容的通知
    assert stored["payload"]["title"] == "九成新键盘"
    assert stored["payload"]["price"] == 700.0
    assert stored["user_id"] == "default"
    assert stored["severity"] == "important"


def test_partial_failure_leaves_pending_then_redelivered(repo, outbox):
    notifier = FakeNotifier(fail_times=1)
    hub = _hub_with(outbox, notifier)
    event = Event(type=EventType.PRICE_DROPPED, task_id="t2", item_id="i2",
                  payload={"new_price": 600.0})

    _dispatch(hub, event)
    assert _rows(repo)[0].status == "pending"

    # 首次直发失败后行仍在「延迟窗口」内，重投线程此时不应抢走它
    # （否则与仍在进行的首次外发并发，正常路径也会重复触达）。
    assert outbox.dispatch_pending(hub._redeliver) == {"sent": 0, "retried": 0, "dead": 0}

    # 下一轮重投由后台线程触发；此处推进到延迟窗口之后，直接驱动同一 send_fn
    now = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
        seconds=hub._outbox_enqueue_delay_s + 5)
    stats = outbox.dispatch_pending(hub._redeliver, now=now)
    assert stats == {"sent": 1, "retried": 0, "dead": 0}
    assert _rows(repo)[0].status == "sent"
    # 重投重建的事件仍带原始正文
    assert notifier.sent_events[-1].payload["new_price"] == 600.0


def test_redeliver_does_not_re_enqueue(repo, outbox):
    notifier = FakeNotifier()
    hub = _hub_with(outbox, notifier)
    event = Event(type=EventType.BUY_SUCCEEDED, task_id="t3", item_id="i3", payload={"order_no": "o3"})
    _dispatch(hub, event)
    before = len(_rows(repo))

    payload = json.loads(_rows(repo)[0].payload_json)
    assert hub._redeliver(payload) is True

    assert len(_rows(repo)) == before  # 重投不得自我入队
    assert notifier.sent_events[-1].item_id == "i3"


def test_unknown_event_type_is_rejected(repo, outbox):
    notifier = FakeNotifier()
    hub = _hub_with(outbox, notifier)
    assert hub._redeliver({"event_type": "not.exists", "task_id": "x"}) is False
    assert notifier.sent_events == []


def test_payload_roundtrip_keeps_body_and_owner():
    event = Event(type=EventType.EVAL_PASSED, task_id="t9", item_id="i9",
                  payload={"score": 88}, user_id="u9")
    rebuilt = _event_from_outbox_payload(_outbox_payload(event))
    assert rebuilt is not None
    assert rebuilt.type is EventType.EVAL_PASSED
    assert rebuilt.payload == {"score": 88}
    assert rebuilt.user_id == "u9"
    assert rebuilt.timestamp.tzinfo is not None


def test_env_interval_guard(monkeypatch):
    from xianyu_hunter.modules.notifier import hub as hub_mod

    monkeypatch.setenv("XH_OUTBOX_INTERVAL_SEC", "abc")
    assert hub_mod._outbox_interval_from_env() == hub_mod.DEFAULT_OUTBOX_INTERVAL_S
    monkeypatch.setenv("XH_OUTBOX_INTERVAL_SEC", "0")
    assert hub_mod._outbox_interval_from_env() == 1.0


def test_prune_keeps_pending_and_recent_rows(repo, outbox):
    """接入生产后每事件一行，必须设保留期，否则表无限膨胀"""
    old_sent = outbox.enqueue("e", "k-old-sent", {"a": 1})
    outbox.mark_sent(old_sent)
    recent_sent = outbox.enqueue("e", "k-sent", {"a": 1})
    outbox.mark_sent(recent_sent)
    outbox.enqueue("e", "k-pending", {"a": 1})
    dead = outbox.enqueue("e", "k-dead", {"a": 1})

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    table = NotificationOutboxRow.__table__
    with repo.engine.begin() as conn:
        conn.execute(table.update().where(table.c.dedup_key == "k-old-sent")
                     .values(sent_at=now - timedelta(days=10)))
        conn.execute(table.update().where(table.c.dedup_key == "k-dead")
                     .values(status="dead", created_at=now - timedelta(days=40),
                             next_retry_at=now - timedelta(days=40)))

    stats = outbox.prune(now=now)
    assert stats == {"sent": 1, "dead": 1}
    assert {r.dedup_key for r in _rows(repo)} == {"k-sent", "k-pending"}


def test_dead_row_is_pruned_by_death_time_not_created_at(repo, outbox):
    """长期 pending 后才死的行不能因为 created_at 老就被立刻清掉"""
    dead = outbox.enqueue("e", "k-late-dead", {"a": 1})
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    table = NotificationOutboxRow.__table__
    with repo.engine.begin() as conn:
        conn.execute(table.update().where(table.c.id == dead).values(
            status="dead", created_at=now - timedelta(days=90),
            next_retry_at=now - timedelta(days=1),   # 昨天才死
        ))

    assert outbox.prune(now=now)["dead"] == 0
    with repo.engine.begin() as conn:
        conn.execute(table.update().where(table.c.id == dead).values(
            next_retry_at=now - timedelta(days=40)))
    assert outbox.prune(now=now)["dead"] == 1


def test_repeated_event_same_ids_gets_its_own_outbox_row(repo, outbox):
    """同一商品第二次降价不能被旧 dedup_key 判成「已入队」而失去补发保护"""
    notifier = FakeNotifier()
    hub = _hub_with(outbox, notifier)
    first = Event(type=EventType.PRICE_DROPPED, task_id="t", item_id="i",
                  payload={"new_price": 600})
    second = Event(type=EventType.PRICE_DROPPED, task_id="t", item_id="i",
                   payload={"new_price": 580}, timestamp=first.timestamp + timedelta(seconds=1))

    _dispatch(hub, first)
    _dispatch(hub, second)
    rows = _rows(repo)
    assert len(rows) == 2, "第二条事件必须有自己的 Outbox 行"
    assert {r.status for r in rows} == {"sent"}


def test_same_event_dispatched_twice_dedupes_by_identity(repo, outbox):
    notifier = FakeNotifier()
    hub = _hub_with(outbox, notifier)
    event = Event(type=EventType.EVAL_PASSED, task_id="t", item_id="i", payload={"score": 90})
    _dispatch(hub, event)
    _dispatch(hub, event)  # 同一个 Event 实例被重复投递
    assert len(_rows(repo)) == 1


def test_digest_events_use_digest_key_not_a_shared_constant(repo, outbox):
    notifier = FakeNotifier()
    hub = _hub_with(outbox, notifier)
    for key in ("digest:hour:2026-12-14T01", "digest:hour:2026-12-14T02"):
        _dispatch(hub, Event(
            type=EventType.NOTIFY_SENT,
            payload={"digest": True, "digest_key": key, "title": key},
            severity="important",
        ))
    rows = _rows(repo)
    assert len(rows) == 2
    assert len({r.dedup_key for r in rows}) == 2


def test_malformed_payload_is_dead_and_does_not_block_next_row(repo, outbox):
    """坏 payload 不能每轮抛异常把后面的行永久饿死"""
    good = outbox.enqueue("notify", "k-good", {"ok": True})
    # 入队后再取 now：good 行的 next_retry_at 用的是 enqueue 时刻，
    # 若 now 取在前面，它会因「尚未到期」被合法跳过，测试就测不到阻塞修复
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    table = NotificationOutboxRow.__table__
    with repo.engine.begin() as conn:
        conn.execute(table.insert().values(
            user_id="default", event_type="bad", payload_json="{not-json",
            dedup_key="k-bad", status="pending", attempts=0,
            next_retry_at=now - timedelta(seconds=5), created_at=now,
        ))

    stats = outbox.dispatch_pending(lambda p: True, now=now)
    assert stats == {"sent": 1, "retried": 0, "dead": 1}
    rows = {r.dedup_key: r for r in _rows(repo)}
    assert rows["k-bad"].status == "dead"
    assert rows["k-bad"].last_error
    assert rows["k-good"].status == "sent" and rows["k-good"].id == good


def test_dead_marking_does_not_overwrite_already_sent_row(repo, outbox):
    """worker 解析失败与直发成功并发时，dead 置态不能把 sent 改回 dead"""
    row_id = outbox.enqueue("notify", "k-race", {"ok": True})
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    assert outbox._claim(row_id, now)
    outbox.mark_sent(row_id)
    outbox._terminate_dead(row_id, "payload 解析失败", now)
    rows = _rows(repo)
    assert len(rows) == 1 and rows[0].status == "sent"
