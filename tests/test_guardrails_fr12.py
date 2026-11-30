"""FR-12 服务端执行护栏校验层（T06790）

覆盖：
1. 六规则（价格上限/类目白名单/每日单量/冷却时间/确认窗口/重复检查）
   全通过 + 每条单独失败的 verdict；
2. Buyer 真实下单前护栏拦截：返回 FAILED、中止原因落执行记录
   （events type=task.buy_guard），且不触碰浏览器；
3. 演练 dry_run 跳过护栏（不产生真实订单，护栏不适用）；
4. tasks.guard_config 列迁移存在 + API PATCH 回读；
5. 每日单量既有护栏命中时也补记执行记录。
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert

from xianyu_hunter.config import Settings
from xianyu_hunter.domain.order import BuyOutcome, BuyResult
from xianyu_hunter.infra.db_models import EventRow, ItemRow, OrderRow, SellerRow, _utcnow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules import guardrails
from xianyu_hunter.modules.buyer import Buyer
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

_TEST_TOKEN = "test-token-fr12"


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


def _seed_task(repo, *, task_id="t1", max_price=200.0, guard_config=None):
    row = {
        "id": task_id, "name": "护栏任务", "keyword": "k", "max_price": max_price,
        "cron": "*/1 * * * *", "use_cron": 0, "interval_seconds": 60.0,
        "mode": "confirm", "status": "running", "user_id": "default",
    }
    if guard_config is not None:
        row["guard_config"] = json.dumps(guard_config, ensure_ascii=False)
    repo.upsert_task(row)


def _seed_item(repo, *, item_id="i1", task_id="t1", price=100.0, last_seen=None,
               raw_json=None):
    repo.upsert_item({
        "id": item_id, "task_id": task_id, "title": f"商品-{item_id}", "price": price,
        "first_seen": last_seen or _utcnow(), "last_seen": last_seen or _utcnow(),
        "is_sold": 0, "user_id": "default", "seller_id": "s1",
        "raw_json": json.dumps(raw_json, ensure_ascii=False) if raw_json else None,
    })


def _seed_real_order(repo, *, order_id="o1", item_id="ix", task_id="t1",
                     status="pending_payment", created_at=None):
    with repo.engine.begin() as conn:
        conn.execute(insert(OrderRow).values(
            id=order_id, task_id=task_id, item_id=item_id, order_no=f"NO{order_id}",
            price=99.0, status=status, type="real",
            created_at=created_at or _utcnow(), user_id="default",
        ))


def _verdict(repo, task_id="t1", item_id="i1", **kw):
    return guardrails.verify_execution_guards(repo, task_id, item_id, **kw)


@pytest.fixture(autouse=True)
def _no_daily_limit(monkeypatch):
    """默认放开每日额度，让各用例只压自己负责的规则"""
    monkeypatch.setattr(guardrails, "_daily_limit", lambda: 0)


def test_all_six_rules_pass(tmp_repo):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    v = _verdict(tmp_repo)
    assert v["passed"] is True
    assert v["failed_keys"] == []
    assert [c["key"] for c in v["checks"]] == list(guardrails.GUARD_KEYS)


def test_price_cap_uses_latest_db_price(tmp_repo):
    _seed_task(tmp_repo, max_price=120.0)
    _seed_item(tmp_repo, price=150.0)
    v = _verdict(tmp_repo)
    assert v["passed"] is False
    assert "price" in v["failed_keys"]
    assert "价格上限" in guardrails.block_message(v)


def test_category_whitelist_pass_fail_and_fail_closed(tmp_repo):
    cfg = {"allowed_categories": ["相机"]}
    _seed_task(tmp_repo, guard_config=cfg)
    _seed_item(tmp_repo, item_id="ok", raw_json={"categoryName": "相机"})
    _seed_item(tmp_repo, item_id="bad", raw_json={"categoryName": "球鞋"})
    _seed_item(tmp_repo, item_id="noev")
    assert _verdict(tmp_repo, item_id="ok")["passed"] is True
    v_bad = _verdict(tmp_repo, item_id="bad")
    assert v_bad["failed_keys"] == ["category"]
    # 启用白名单但商品无类目证据 → fail-closed
    v_noev = _verdict(tmp_repo, item_id="noev")
    assert "category" in v_noev["failed_keys"]
    assert "缺少类目" in next(c["reason"] for c in v_noev["checks"] if c["key"] == "category")


def test_daily_quota_blocks_after_limit(tmp_repo, monkeypatch):
    monkeypatch.setattr(guardrails, "_daily_limit", lambda: 1)
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    _seed_real_order(tmp_repo, order_id="od", item_id="other")
    v = _verdict(tmp_repo)
    assert v["failed_keys"] == ["daily"]
    assert "上限 1" in next(c["reason"] for c in v["checks"] if c["key"] == "daily")


def test_cooldown_and_window_from_guard_config(tmp_repo):
    cfg = {"cooldown_seconds": 600, "confirm_window_minutes": 30}
    _seed_task(tmp_repo, guard_config=cfg)
    _seed_item(tmp_repo, last_seen=_utcnow() - timedelta(minutes=40))
    _seed_real_order(tmp_repo, order_id="oc", item_id="prev",
                     created_at=_utcnow() - timedelta(seconds=60))
    v = _verdict(tmp_repo)
    assert set(v["failed_keys"]) == {"cooldown", "window"}
    # 冷却已过 + 证据新鲜 → 两条都放行
    with tmp_repo.engine.begin() as conn:
        conn.execute(OrderRow.__table__.update().where(OrderRow.id == "oc")
                     .values(created_at=_utcnow() - timedelta(hours=2)))
        conn.execute(ItemRow.__table__.update().where(ItemRow.id == "i1")
                     .values(last_seen=_utcnow() - timedelta(minutes=5)))
    assert _verdict(tmp_repo)["passed"] is True


def test_duplicate_existing_order_blocks(tmp_repo):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    _seed_real_order(tmp_repo, order_id="odup", item_id="i1")
    v = _verdict(tmp_repo)
    assert v["failed_keys"] == ["duplicate"]


def test_missing_task_or_item_fails_price_not_silently(tmp_repo):
    _seed_task(tmp_repo)
    v = _verdict(tmp_repo, item_id="ghost")
    assert "price" in v["failed_keys"]
    v2 = _verdict(tmp_repo, task_id="tghost", item_id="i1")
    assert "price" in v2["failed_keys"]


def _guard_events(repo):
    """返回护栏事件的 payload 字符串列表（列查询，绕开实体 select 的行包装差异）"""
    from sqlalchemy import select
    with repo.engine.connect() as conn:
        rows = conn.execute(select(EventRow.payload).where(
            EventRow.type == guardrails.GUARD_EVENT_TYPE)).all()
    return [r[0] for r in rows]


def test_buyer_blocks_real_buy_before_browser(tmp_repo, monkeypatch):
    """护栏拦截：FAILED + 中止原因落执行记录；browser=None 证明未触碰浏览器"""
    _seed_task(tmp_repo, max_price=120.0)
    _seed_item(tmp_repo, price=150.0, raw_json={"categoryName": "相机"})
    monkeypatch.setattr(guardrails, "_daily_limit", lambda: 0)
    buyer = Buyer(browser=None, repository=tmp_repo)
    res = asyncio.run(buyer.buy("t1", "i1", expected_price=150.0))
    assert res.outcome == BuyOutcome.FAILED
    assert "执行护栏拦截" in (res.error or "")
    assert "价格上限" in res.error
    events = _guard_events(tmp_repo)
    assert len(events) == 1
    payload = json.loads(events[0])
    assert payload["passed"] is False and payload["failed_keys"] == ["price"]
    assert payload["version"] == guardrails.GUARD_VERSION


def test_buyer_skips_guards_for_dry_run(tmp_repo, monkeypatch):
    _seed_task(tmp_repo, max_price=120.0)
    _seed_item(tmp_repo, price=150.0)
    buyer = Buyer(browser=None, repository=tmp_repo)

    async def _fake_attempt(task_id, item_id, expected_price, page, dry_run):
        return None, BuyResult(outcome=BuyOutcome.FAILED, error="reached-attempt")

    monkeypatch.setattr(buyer, "_run_buy_attempt", _fake_attempt)
    res = asyncio.run(buyer.buy("t1", "i1", expected_price=150.0, dry_run=True))
    # 护栏不拦截演练（演练不产生真实订单），且未落护栏事件
    assert res.error == "reached-attempt"
    assert _guard_events(tmp_repo) == []


def test_daily_limit_hit_also_records_guard_event(tmp_repo, monkeypatch):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)
    _seed_real_order(tmp_repo, order_id="oday", item_id="other")
    monkeypatch.setattr(Buyer, "_daily_order_limit", lambda self: 1)
    buyer = Buyer(browser=None, repository=tmp_repo)
    res = asyncio.run(buyer.buy("t1", "i1", expected_price=100.0))
    assert res.outcome == BuyOutcome.FAILED
    assert "单日抢单上限" in res.error
    events = _guard_events(tmp_repo)
    assert len(events) == 1
    payload = json.loads(events[0])
    assert payload["failed_keys"] == ["daily"]


def test_guard_config_column_migrated_and_readable(tmp_repo):
    """既有库升级后 tasks.guard_config 列存在且可整行读写"""
    from sqlalchemy import text
    with tmp_repo.engine.connect() as conn:
        cols = {r[1] for r in conn.execute(text("PRAGMA table_info(tasks)"))}
    assert "guard_config" in cols
    _seed_task(tmp_repo, guard_config={"cooldown_seconds": 90})
    assert guardrails.parse_guard_config(tmp_repo.get_task("t1"))["cooldown_seconds"] == 90


def test_task_patch_roundtrip_guard_config(tmp_repo, client):
    _seed_task(tmp_repo)
    _seed_item(tmp_repo)  # seller 类目证据等不影响本用例
    resp = client.patch("/api/tasks/t1", headers=_headers(), json={
        "guard_config": {"allowed_categories": ["相机"], "confirm_window_minutes": 15},
    })
    assert resp.status_code == 200, resp.text
    raw = tmp_repo.get_task("t1")["guard_config"]
    cfg = guardrails.parse_guard_config({"guard_config": raw})
    assert cfg["allowed_categories"] == ["相机"]
    assert cfg["confirm_window_minutes"] == 15
    # 传 null 清除覆盖（三态语义与其余 config 覆盖字段一致）
    client.patch("/api/tasks/t1", headers=_headers(), json={"guard_config": None})
    assert tmp_repo.get_task("t1")["guard_config"] is None


def test_seller_row_not_needed_import_guard():
    """import 冒烟：guardrails 不反向依赖 web 层（模块分层守卫）"""
    import inspect

    src = inspect.getsource(guardrails)
    assert "xianyu_hunter.web" not in src
    assert SellerRow is not None  # noqa: F401 - 仅确认测试可导入 db_models
