"""FR-13 执行回放 + FR-14 异常恢复与幂等（T06791）

覆盖：
1. trace_id ContextVar 注入 save_event / list_events_by_trace 正序取链；
2. build_replay：六阶段快照 → 步骤骨架、事件归步、error 事件改判、notify 派生、操作者；
3. digest 防篡改（重算比对、篡改后 intact=false、bundle 端点 409）；
4. sanitize 脱敏（敏感键 + 手机号）；
5. 诊断包 zip（replay.json/replay.md/manifest.json，manifest 各文件 SHA256）；
6. /api/replay build/latest/get/history/bundle 端点行为（400/404/200/409）；
7. FR-14 重试三重门：非 failed 409、冷却 409、上限 429、幂等 skipped_duplicate、
   成功落单并写 task.buy_retry 执行记录。
"""
from __future__ import annotations

import hashlib
import io
import json
import tempfile
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert, update

from xianyu_hunter.config import Settings
from xianyu_hunter.domain.order import BuyOutcome, BuyResult
from xianyu_hunter.infra.db_models import EventRow, OrderRow, _utcnow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.infra.request_context import (
    new_trace_scope, reset_trace_scope,
)
from xianyu_hunter.modules import replay
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.routes import api_orders

_TEST_TOKEN = "test-token-fr13"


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

            class _Empty:
                notifiers = []
                browser = None

            self.notifier_hub = _Empty()
            self.collector = _Empty()

    app.dependency_overrides[get_container] = lambda: _FakeContainer(tmp_repo)
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_TEST_TOKEN}"}


def _snapshot(run_id="r1", *, execute_status="done"):
    return {
        "run_id": run_id,
        "status": "done",
        "started_at": "2026-11-30T00:00:00+00:00",
        "finished_at": "2026-11-30T00:01:00+00:00",
        "stages": [
            {"key": "collect", "status": "done", "duration_ms": 100},
            {"key": "dedup", "status": "done", "duration_ms": 5},
            {"key": "evaluate", "status": "done", "duration_ms": 800},
            {"key": "decide", "status": "done", "duration_ms": 1},
            {"key": "execute", "status": execute_status, "duration_ms": 50,
             "failure_reason": None if execute_status == "done" else "确认页异常"},
            {"key": "review", "status": "skipped", "duration_ms": 0},
        ],
    }


def _seed_task(repo, *, task_id="t1", execution_state=None):
    row = {
        "id": task_id, "name": "回放任务", "keyword": "k", "max_price": 200.0,
        "cron": "*/1 * * * *", "use_cron": 0, "interval_seconds": 60.0,
        "mode": "confirm", "status": "running", "user_id": "default",
    }
    if execution_state is not None:
        row["execution_state"] = json.dumps(execution_state, ensure_ascii=False)
    repo.upsert_task(row)


def _seed_item(repo, *, item_id="i1", task_id="t1", price=100.0):
    repo.upsert_item({
        "id": item_id, "task_id": task_id, "title": f"商品-{item_id}", "price": price,
        "first_seen": _utcnow(), "last_seen": _utcnow(),
        "is_sold": 0, "user_id": "default", "seller_id": "s1",
    })


def _seed_order(repo, *, order_id="o1", item_id="i1", task_id="t1",
                status="failed", created_at=None, order_type="real"):
    with repo.engine.begin() as conn:
        conn.execute(insert(OrderRow).values(
            id=order_id, task_id=task_id, item_id=item_id, order_no=f"NO{order_id}",
            price=99.0, status=status, type=order_type,
            created_at=created_at or _utcnow(), user_id="default",
        ))


def _emit(repo, trace_id, *, etype, stage="misc", level="info", message="m",
          payload=None, task_id="t1"):
    """模拟 worker 轮次内落事件：trace 作用域内 save_event 自动带链路号"""
    token = new_trace_scope(trace_id)
    try:
        repo.save_event({
            "type": etype, "stage": stage, "task_id": task_id, "level": level,
            "message": message, "user_id": "default",
            "payload": json.dumps(payload or {}, ensure_ascii=False),
        })
    finally:
        reset_trace_scope(token)


# ---------------------------------------------------------------------------
# FR-13：trace 注入与链路查询
# ---------------------------------------------------------------------------

def test_trace_scope_injects_save_event(tmp_repo):
    _seed_task(tmp_repo)
    token = new_trace_scope("tr-abc")
    try:
        repo_id = tmp_repo.save_event({
            "type": "task.search_done", "stage": "search", "task_id": "t1",
            "level": "info", "message": "搜索完成", "user_id": "default",
        })
        assert repo_id > 0
    finally:
        reset_trace_scope(token)
    # 出作用域后不再注入
    tmp_repo.save_event({
        "type": "task.search_done", "stage": "search", "task_id": "t1",
        "level": "info", "message": "范围外", "user_id": "default",
    })
    rows = tmp_repo.list_events_by_trace("tr-abc")
    assert [r["message"] for r in rows] == ["搜索完成"]


def test_list_events_by_trace_ascending(tmp_repo):
    _seed_task(tmp_repo)
    for i in range(3):
        _emit(tmp_repo, "tr-order", etype="item.discovered", message=f"e{i}")
    rows = tmp_repo.list_events_by_trace("tr-order")
    assert [r["message"] for r in rows] == ["e0", "e1", "e2"]
    assert all(r["trace_id"] == "tr-order" for r in rows)


# ---------------------------------------------------------------------------
# FR-13：build_replay 步骤/状态/操作者
# ---------------------------------------------------------------------------

def test_build_replay_steps_and_notify(tmp_repo):
    _seed_task(tmp_repo, execution_state=_snapshot())
    _emit(tmp_repo, "r1", etype="task.search_done", stage="search", message="搜索完成")
    _emit(tmp_repo, "r1", etype="eval.passed", stage="evaluate", message="通过筛选",
          payload={"score": 0.9, "cookie": "SECRET=1", "note": "联系13812345678"})
    _emit(tmp_repo, "r1", etype="notify.sent", stage="notify", message="已推送")
    r = replay.build_replay(tmp_repo, task_id="t1")
    assert r is not None
    assert r["trace_id"] == "r1" and r["run_id"] == "r1"
    assert [s["key"] for s in r["steps"]] == [k for k, _ in replay.STEP_DEFINITIONS]
    by_key = {s["key"]: s for s in r["steps"]}
    assert by_key["collect"]["status"] == "passed"
    assert by_key["notify"]["status"] == "passed"
    assert by_key["dedup"]["status"] == "passed"
    assert r["summary"]["failed_steps"] == []
    assert r["summary"]["event_count"] == 3
    # task.replay 自身不会进证据（排除逻辑），证据事件已脱敏
    types = [e["type"] for e in r["evidence"]["events"]]
    assert "task.replay" not in types
    ev = next(e for e in r["evidence"]["events"] if e["type"] == "eval.passed")
    assert ev["payload"]["cookie"] == "***"
    assert "138****5678" in ev["payload"]["note"] and "13812345678" not in ev["payload"]["note"]
    # 操作者：全部事件 user_id=default
    assert by_key["collect"]["operator"] == "system(default)"


def test_build_replay_error_event_rewrites_step(tmp_repo):
    _seed_task(tmp_repo, execution_state=_snapshot())
    _emit(tmp_repo, "r1", etype="buy.failed", stage="buy", level="error",
          message="确认页超时", payload={"reason": "timeout"})
    r = replay.build_replay(tmp_repo, task_id="t1")
    execute = next(s for s in r["steps"] if s["key"] == "execute")
    assert execute["status"] == "failed"
    assert execute["error_code"] == "确认页超时"
    assert r["summary"]["failed_steps"] == ["execute"]
    assert next(s for s in r["steps"] if s["key"] == "notify")["status"] == "skipped"


def test_build_replay_task_missing_returns_none(tmp_repo):
    assert replay.build_replay(tmp_repo, task_id="nope") is None


# ---------------------------------------------------------------------------
# FR-13：digest 防篡改与脱敏函数
# ---------------------------------------------------------------------------

def test_digest_stable_and_tamper_detected(tmp_repo):
    _seed_task(tmp_repo, execution_state=_snapshot())
    _emit(tmp_repo, "r1", etype="eval.passed", stage="evaluate", message="ok")
    r = replay.build_replay(tmp_repo, task_id="t1")
    assert replay.verify_digest(r) is True
    tampered = json.loads(json.dumps(r))
    tampered["summary"]["failed_steps"] = ["execute"]
    assert replay.verify_digest(tampered) is False


def test_digest_independent_of_key_order():
    a = {"z": 1, "a": {"y": 2, "b": [3, {"d": 4, "c": 5}]}, "digest": "x"}
    b = {"a": {"b": [3, {"c": 5, "d": 4}], "y": 2}, "z": 1, "digest": "x"}
    assert replay.digest_of(a) == replay.digest_of(b)


def test_sanitize_recursive():
    out = replay.sanitize({
        "token": "abc", "nested": {"phone": "13800001111"},
        "list": [{"access_token": "t", "ok": 1}], "desc": "尾号13912345678",
    })
    assert out["token"] == "***"
    assert out["nested"]["phone"] == "***"
    assert out["list"][0]["access_token"] == "***"
    assert out["list"][0]["ok"] == 1
    assert "139****5678" in out["desc"]


def test_sanitize_converts_datetime_for_digest():
    ts = datetime(2026, 12, 11, 9, 30, 15, tzinfo=timezone.utc)
    payload = {
        "evidence": {"orders": [{"created_at": ts, "delivery_date": date(2026, 12, 12)}]},
    }
    out = replay.sanitize(payload)
    order = out["evidence"]["orders"][0]
    assert order["created_at"] == "2026-12-11T09:30:15+00:00"
    assert order["delivery_date"] == "2026-12-12"
    # digest_of 内部会 json.dumps；此前 datetime 会在这里抛 TypeError
    assert len(replay.digest_of(out)) == 64


# ---------------------------------------------------------------------------
# FR-13：落库、历史与诊断包
# ---------------------------------------------------------------------------

def test_save_and_load_replay_roundtrip(tmp_repo):
    _seed_task(tmp_repo, execution_state=_snapshot())
    _emit(tmp_repo, "r1", etype="task.search_done", stage="search", message="搜索完成")
    r = replay.build_replay(tmp_repo, task_id="t1")
    replay.save_replay(tmp_repo, r)
    loaded = replay.load_replay_by_trace(tmp_repo, "r1")
    assert loaded is not None and loaded["digest"] == r["digest"]
    history = replay.list_replays(tmp_repo, "t1")
    assert len(history) == 1
    assert history[0]["trace_id"] == "r1" and history[0]["intact"] is True


def test_bundle_zip_contents(tmp_repo):
    _seed_task(tmp_repo, execution_state=_snapshot())
    _emit(tmp_repo, "r1", etype="eval.passed", stage="evaluate", message="ok")
    r = replay.build_replay(tmp_repo, task_id="t1")
    blob = replay.build_bundle(r)
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        names = set(zf.namelist())
        assert names == {"replay.json", "replay.md", "manifest.json"}
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["intact"] is True and manifest["replay_digest"] == r["digest"]
        for fname, sha in manifest["files"].items():
            assert hashlib.sha256(zf.read(fname)).hexdigest() == sha
        assert "13812345678" not in zf.read("replay.json").decode("utf-8")


# ---------------------------------------------------------------------------
# FR-13：API 端点
# ---------------------------------------------------------------------------

def test_api_build_and_get_and_bundle(tmp_repo, client):
    _seed_task(tmp_repo, execution_state=_snapshot("r9"))
    _emit(tmp_repo, "r9", etype="task.search_done", stage="search", message="搜索完成")
    res = client.post("/api/replay/build", json={"task_id": "t1", "trace_id": "r9"},
                      headers=_headers())
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["intact"] is True and body["replay"]["trace_id"] == "r9"

    got = client.get("/api/replay/r9", headers=_headers())
    assert got.status_code == 200 and got.json()["intact"] is True

    latest = client.get("/api/replay/latest", params={"task_id": "t1"}, headers=_headers())
    assert latest.status_code == 200
    assert latest.json()["source"] == "stored"

    bundle = client.get("/api/replay/r9/bundle", headers=_headers())
    assert bundle.status_code == 200
    assert bundle.content[:2] == b"PK"
    assert "replay-r9.zip" in bundle.headers["content-disposition"]

    hist = client.get("/api/replay/history/t1", headers=_headers())
    assert hist.status_code == 200 and len(hist.json()["replays"]) == 1


def test_api_latest_with_datetime_order_returns_200(tmp_repo, client):
    """T08738 回归：orders.created_at 是 datetime，latest 不能再 500。"""
    _seed_task(tmp_repo, execution_state=_snapshot("r-dt"))
    _seed_item(tmp_repo)
    _seed_order(
        tmp_repo,
        created_at=datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc),
    )
    _emit(tmp_repo, "r-dt", etype="order.failed", stage="execute", message="抢单失败")
    built = client.post(
        "/api/replay/build", json={"task_id": "t1", "trace_id": "r-dt"}, headers=_headers(),
    )
    assert built.status_code == 200, built.text
    latest = client.get("/api/replay/latest", params={"task_id": "t1"}, headers=_headers())
    assert latest.status_code == 200, latest.text
    assert latest.json()["source"] == "stored"


def test_api_build_validation_errors(client):
    assert client.post("/api/replay/build", json={}, headers=_headers()).status_code == 400
    assert client.post("/api/replay/build", json={"task_id": "ghost"},
                       headers=_headers()).status_code == 404
    assert client.get("/api/replay/no-such-trace", headers=_headers()).status_code == 404
    assert client.get("/api/replay/latest", params={"task_id": "ghost"},
                      headers=_headers()).status_code == 404


def test_api_tampered_replay_intact_false_and_bundle_forbidden(tmp_repo, client):
    _seed_task(tmp_repo, execution_state=_snapshot("r8"))
    _emit(tmp_repo, "r8", etype="eval.passed", stage="evaluate", message="ok")
    r = replay.build_replay(tmp_repo, task_id="t1", trace_id="r8")
    replay.save_replay(tmp_repo, r)
    forged = json.loads(json.dumps(r))
    forged["run_status"] = "hacked"
    with tmp_repo.engine.begin() as conn:
        conn.execute(
            update(EventRow)
            .where(EventRow.type == replay.REPLAY_EVENT_TYPE)
            .values(payload=json.dumps(forged, ensure_ascii=False))
        )
    got = client.get("/api/replay/r8", headers=_headers())
    assert got.status_code == 200 and got.json()["intact"] is False
    bundle = client.get("/api/replay/r8/bundle", headers=_headers())
    assert bundle.status_code == 409


# ---------------------------------------------------------------------------
# FR-14：失败单人工重试三重门
# ---------------------------------------------------------------------------

class _FakeLock:
    def __init__(self):
        self.acquired = 0
        self.released = 0

    async def acquire(self, priority=None):
        self.acquired += 1
        return True

    def release(self):
        self.released += 1


class _FakeBuyer:
    def __init__(self, result=None, exc=None):
        self.calls = []
        self.result = result
        self.exc = exc

    async def buy(self, **kwargs):
        self.calls.append(kwargs)
        if self.exc:
            raise self.exc
        return self.result


def _retry_container(tmp_repo, buyer):
    lock = _FakeLock()

    class _C:
        pass

    c = _C()
    c.repo = tmp_repo
    c.buyer = buyer
    c.browser_lock = lock
    return c, lock


@pytest.fixture
def retry_env(tmp_repo, monkeypatch):
    """把重试端点的外部依赖（登录态/浏览器 Cookie 同步/buyer 配置）全部换成可控桩"""

    async def _noop_prereqs(container, user_id="default"):
        return None

    async def _noop_cookie(*a, **kw):
        return None

    monkeypatch.setattr(api_orders, "_ensure_takeover_prerequisites", _noop_prereqs)
    monkeypatch.setattr(
        "xianyu_hunter.web.services.cookie_runtime_sync."
        "inject_cookie_store_to_worker_browser", _noop_cookie,
    )

    def _install(cooldown=0, max_retry=3, buyer=None):
        monkeypatch.setattr(
            "xianyu_hunter.infra.yaml_config.get_config",
            lambda: SimpleNamespace(buyer=SimpleNamespace(
                retry_cooldown_seconds=cooldown, max_retry_per_order=max_retry)),
        )
        container, lock = _retry_container(tmp_repo, buyer or _FakeBuyer())
        app.dependency_overrides[get_container] = lambda: container
        return container, lock

    yield _install
    app.dependency_overrides.clear()


def _success_result():
    order = SimpleNamespace(order_no="NO-NEW", price=99.0,
                            status=SimpleNamespace(value="pending_payment"))
    return BuyResult(outcome=BuyOutcome.SUCCESS, order=order)


def test_retry_unknown_order_404(tmp_repo, client, retry_env):
    retry_env()
    res = client.post("/api/orders/ghost/retry", headers=_headers())
    assert res.status_code == 404


def test_retry_non_failed_order_409(tmp_repo, client, retry_env):
    _seed_task(tmp_repo)
    _seed_order(tmp_repo, order_id="o-ok", status="pending_payment")
    retry_env()
    res = client.post("/api/orders/o-ok/retry", headers=_headers())
    assert res.status_code == 409
    assert "failed" in res.json()["detail"]


def test_retry_cooldown_409(tmp_repo, client, retry_env):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    _seed_order(tmp_repo, order_id="o1", status="failed", created_at=_utcnow())
    retry_env(cooldown=600)
    res = client.post("/api/orders/o1/retry", headers=_headers())
    assert res.status_code == 409
    assert "冷却" in res.json()["detail"]


def test_retry_max_attempts_429(tmp_repo, client, retry_env):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    old = _utcnow() - timedelta(days=1)
    for i in range(3):
        _seed_order(tmp_repo, order_id=f"o{i}", status="failed", created_at=old)
    retry_env(cooldown=0, max_retry=3)
    res = client.post("/api/orders/o0/retry", headers=_headers())
    assert res.status_code == 429
    assert "上限" in res.json()["detail"]


def test_retry_idempotent_skip(tmp_repo, client, retry_env):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    _seed_order(tmp_repo, order_id="o-f", status="failed",
                created_at=_utcnow() - timedelta(days=2))
    _seed_order(tmp_repo, order_id="o-s", status="pending_payment")
    retry_env()
    res = client.post("/api/orders/o-f/retry", headers=_headers())
    assert res.status_code == 200
    assert res.json()["outcome"] == "skipped_duplicate"


def test_retry_success_writes_event(tmp_repo, client, retry_env):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    _seed_order(tmp_repo, order_id="o1", status="failed",
                created_at=_utcnow() - timedelta(days=1))
    buyer = _FakeBuyer(result=_success_result())
    _, lock = retry_env(cooldown=0, max_retry=3, buyer=buyer)
    res = client.post("/api/orders/o1/retry", headers=_headers())
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True and body["outcome"] == "success"
    # attempts 语义=历史落单尝试数（含被重试的失败单 o1），本次为累计第 2 次尝试
    assert body["retry"] == {"source_order_id": "o1", "attempt": 2, "max_retry": 3}
    assert buyer.calls[0]["task_id"] == "t1"
    assert buyer.calls[0]["item_id"] == "i1"
    assert lock.acquired == 1 and lock.released == 1
    events = [e for e in tmp_repo.list_events(task_id="t1", limit=50)
              if e["type"] == "task.buy_retry"]
    assert len(events) == 1
    assert events[0]["level"] == "info"
    payload = json.loads(events[0]["payload"]) if isinstance(events[0]["payload"], str) \
        else events[0]["payload"]
    assert payload["source_order_id"] == "o1" and payload["outcome"] == "success"


def test_retry_buyer_failure_writes_warning_event(tmp_repo, client, retry_env):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    _seed_order(tmp_repo, order_id="o1", status="failed",
                created_at=_utcnow() - timedelta(days=1))
    buyer = _FakeBuyer(exc=RuntimeError("浏览器断连"))
    _, lock = retry_env(cooldown=0, buyer=buyer)
    res = client.post("/api/orders/o1/retry", headers=_headers())
    assert res.status_code == 500
    assert "浏览器断连" in res.json()["detail"]
    assert lock.acquired == 1 and lock.released == 1
    events = [e for e in tmp_repo.list_events(task_id="t1", limit=50)
              if e["type"] == "task.buy_retry"]
    assert len(events) == 1 and events[0]["level"] == "warning"
