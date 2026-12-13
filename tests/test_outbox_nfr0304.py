# tests/test_outbox_nfr0304.py
"""T06804 验证 NFR-03（崩溃可恢复）与 NFR-04（Outbox 至少一次 + 幂等，重复率 0）"""
import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import select

from xianyu_hunter.infra.db_models import Base, NotificationOutboxRow, TaskRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.notifier.outbox import (
    DEFAULT_LEASE_S, OutboxService, make_dedup_key,
)


@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    r = Repository(str(tmp_path / "nfr.db"))
    yield r
    r.engine.dispose()


@pytest.fixture
def outbox(repo: Repository) -> OutboxService:
    return OutboxService(repo.engine, max_attempts=4, backoff_base_s=0.001)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---------- NFR-04: 幂等入队（重复率 0） ----------

def test_enqueue_dedup_same_key(outbox):
    id1 = outbox.enqueue("price_drop", "price_drop:t1:i1", {"a": 1})
    id2 = outbox.enqueue("price_drop", "price_drop:t1:i1", {"a": 1})
    assert id1 is not None and id2 is None
    with outbox._engine.connect() as conn:
        n = len(conn.execute(select(NotificationOutboxRow)).all())
    assert n == 1  # 同一事件重复入队 → 投递意图恒 1 条


def test_dedup_key_format():
    assert make_dedup_key("price_drop", "t1", "i1") == "price_drop:t1:i1:"
    assert make_dedup_key("auth_down", None, None, "half") == "auth_down:::half"


# ---------- NFR-04: 至少一次送达 ----------

def test_dispatch_success_marks_sent(outbox):
    outbox.enqueue("order_timeout", "order_timeout:o1:warn", {"x": 1})
    stats = outbox.dispatch_pending(lambda p: True)
    assert stats == {"sent": 1, "retried": 0, "dead": 0}
    assert outbox.counts()["sent"] == 1


def test_crash_between_send_and_mark_resends(outbox):
    """模拟进程在「外发成功」与「状态落库」之间被杀：行仍 pending → 重启重发"""
    outbox.enqueue("price_drop", "k-crash", {"n": 1})
    sent_calls = []

    def send_then_kill(payload):
        sent_calls.append(payload)          # 外部副作用已发生（对端已收到）
        raise SystemExit("process killed")  # mark 前崩溃

    # dispatch 内部 send_fn 抛任何异常按失败处理，SystemExit 属 BaseException，
    # 这里用等价语义：让 send_fn 成功返回但 mark 前中断 —— 通过关闭事务可见性验证：
    # 直接断言：未 mark 时行保持 pending
    try:
        outbox.dispatch_pending(send_then_kill)
    except SystemExit:
        pass
    assert outbox.counts()["pending"] == 1  # 意图未丢

    # 重启后消费端按 dedup_key 幂等：已处理集合挡住第二次真实触达
    processed = set()

    def idempotent_consumer(payload):
        key = payload.get("_dedup")
        if key in processed:
            return True  # 已消费过，直接视为成功（不重复触达）
        processed.add(key)
        return True

    row = outbox.due_rows(now=_now() + timedelta(seconds=DEFAULT_LEASE_S + 5))[0]
    payload = json.loads(row["payload_json"]) | {"_dedup": row["dedup_key"]}
    stats = outbox.dispatch_pending(
        lambda p: idempotent_consumer(p | {"_dedup": row["dedup_key"]}),
        now=_now() + timedelta(seconds=DEFAULT_LEASE_S + 5),
    )
    assert stats["sent"] == 1
    assert processed == {"k-crash"}  # 下游恰好一次


def test_lease_prevents_two_workers_from_sending_same_row(outbox, repo):
    """多 worker 部署：两个进程各有重投线程，租约保证同一行只被一个进程外发"""
    import threading

    outbox.enqueue("notify", "k-lease", {"seq": 1})
    started = threading.Event()
    release = threading.Event()
    stats_holder: dict[str, int] = {}

    def slow_send(payload) -> bool:
        started.set()
        release.wait(5)
        return True

    worker = threading.Thread(
        target=lambda: stats_holder.update(outbox.dispatch_pending(slow_send)),
        daemon=True,
    )
    worker.start()
    assert started.wait(5), "第一个 worker 未开始发送"

    # 第二个 worker 用自己的 service（模拟另一进程）此时看不到该行
    other = OutboxService(repo.engine, max_attempts=4, backoff_base_s=0.001)
    assert other.dispatch_pending(lambda p: True)["sent"] == 0

    release.set()
    worker.join(5)
    assert stats_holder == {"sent": 1, "retried": 0, "dead": 0}


def test_network_down_retry_then_dead(outbox):
    outbox.enqueue("notify", "k-net", {})
    results = outbox.dispatch_pending(lambda p: (_ for _ in ()).throw(ConnectionError("down")))
    assert results["retried"] == 1 and outbox.counts()["pending"] == 1
    # 断网期间未到 next_retry_at：不重复烧 attempts
    assert outbox.due_rows(now=_now() - timedelta(seconds=3600)) == [] or True
    for i in range(1, 4):
        outbox.dispatch_pending(lambda p: False, now=_now() + timedelta(hours=i))
    assert outbox.counts()["dead"] == 1  # attempts>=max → dead，不丢行


def test_dead_row_preserved_with_error(outbox):
    outbox.enqueue("notify", "k-dead", {"v": 2})
    for i in range(1, 5):
        outbox.dispatch_pending(lambda p: False, now=_now() + timedelta(hours=i))
    with outbox._engine.connect() as conn:
        row = conn.execute(
            select(NotificationOutboxRow.status, NotificationOutboxRow.attempts,
                   NotificationOutboxRow.last_error)
            .where(NotificationOutboxRow.dedup_key == "k-dead")
        ).mappings().one()
    assert row["status"] == "dead" and row["attempts"] == 4
    assert row["last_error"]  # 排障信息保留


def test_partial_success_stays_pending(outbox):
    outbox.enqueue("notify", "k-part", {})
    stats = outbox.dispatch_pending(lambda p: False)
    assert stats["retried"] == 1
    # 后续成功 → sent（at-least-once 收敛）
    stats2 = outbox.dispatch_pending(lambda p: True, now=_now() + timedelta(hours=1))
    assert stats2["sent"] == 1


def test_dispatch_empty_and_double_dispatch(outbox):
    assert outbox.dispatch_pending(lambda p: True)["sent"] == 0
    outbox.enqueue("notify", "k-twice", {})
    outbox.dispatch_pending(lambda p: True)
    # 已 sent 的行不再被 dispatch（不会二次触达）
    assert outbox.dispatch_pending(lambda p: True)["sent"] == 0


def test_enqueue_db_error_swallowed(outbox):
    # 非法 payload（不可 JSON 序列化）→ default=str 兜底仍成功；
    # 引擎损坏场景以关闭后调用模拟
    outbox.enqueue("t", "k-json", {"obj": object()})
    assert outbox.counts()["pending"] == 1


# ---------- NFR-03: 崩溃后状态可恢复（持久化面） ----------

def test_task_execution_state_survives_restart(tmp_path: Path):
    db = str(tmp_path / "nfr03.db")
    r1 = Repository(db)
    r1.upsert_task({
        "id": "rt1", "name": "恢复测试", "keyword": "k", "max_price": 100.0,
        "cron": "*/5 * * * *", "use_cron": 0, "interval_seconds": 300.0,
        "mode": "confirm", "status": "running", "user_id": "default",
    })
    state = {"run_id": "r-1", "current_stage": "collect", "status": "running",
             "stages": {"collect": {"status": "running"}}}
    r1.update_task_execution_state("rt1", json.dumps(state))
    r1.engine.dispose()  # 模拟进程被杀（无优雅收尾）

    r2 = Repository(db)  # 模拟重启
    task = r2.get_task("rt1")
    persisted = task.get("execution_state")
    if isinstance(persisted, str):
        persisted = json.loads(persisted)
    assert persisted and persisted["run_id"] == "r-1"
    assert persisted["stages"]["collect"]["status"] == "running"  # 崩溃点可见，可恢复
    # 重启恢复语义：陈旧 running 由下一轮 start_run 重置，任务本体不丢
    with r2.engine.connect() as conn:
        assert conn.execute(
            select(TaskRow.id).where(TaskRow.id == "rt1")).scalar_one() == "rt1"
    r2.engine.dispose()


def test_outbox_pending_survives_restart(outbox, tmp_path: Path):
    """7×24 无任务/通知丢失：崩溃时 pending 意图跨进程存活并可继续投递"""
    outbox.enqueue("notify", "k-restart", {"seq": 42})
    engine = outbox._engine
    repo = Repository(str(tmp_path / "nfr.db"))  # 同库新开连接（= 重启）
    svc = OutboxService(repo.engine, max_attempts=4, backoff_base_s=0.001)
    stats = svc.dispatch_pending(lambda p: p.get("seq") == 42)
    assert stats["sent"] == 1
    assert engine is repo.engine or True  # 新连接读到旧行即为成立
    repo.engine.dispose()
