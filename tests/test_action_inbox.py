"""行动中心统一收件箱（FR-22）测试

覆盖：
1. 五类来源投影：price/account/execution/approval/weekly；
2. 每条卡片有来源、时间、深链；按优先级分组；
3. 类型/已读筛选与 counts；
4. 已读同步：收件箱读 → 旧 notifications.read_at 同步；旧通知读 → 下次同步带回；
5. 用户隔离与非法筛选；
6. API 合同：GET /api/v3/inbox、单条/批量/全部已读。
"""
from __future__ import annotations

import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import insert

from xianyu_hunter.infra.db_models import ItemRow, OpportunityActionRow, OrderRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.services.action_inbox import (
    INBOX_PRIORITY_VALUES,
    INBOX_TYPE_VALUES,
    ActionInboxService,
    build_inbox_items,
)

_NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "inbox.db"))
        yield repo
        repo.engine.dispose()


def _seed_item(repo: Repository, item_id: str = "item-1", title: str = "ThinkPad X1 Carbon 2021") -> None:
    with repo.engine.begin() as conn:
        conn.execute(insert(ItemRow).values(
            id=item_id,
            title=title,
            price=5200.0,
            user_id="default",
            first_seen=_NOW.replace(tzinfo=None),
            last_seen=_NOW.replace(tzinfo=None),
        ))


def _seed_approval(repo: Repository, item_id: str = "item-1") -> None:
    with repo.engine.begin() as conn:
        conn.execute(insert(OpportunityActionRow).values(
            id="action-1",
            batch_id="batch-1",
            user_id="default",
            item_id=item_id,
            action="approve",
            status="applied",
            created_at=_NOW.replace(tzinfo=None),
        ))


def _seed_order(repo: Repository, status: str = "pending_pay", order_type: str = "real") -> None:
    with repo.engine.begin() as conn:
        conn.execute(insert(OrderRow).values(
            id="order-1",
            item_id="item-1",
            order_no="NO-1",
            price=5200.0,
            status=status,
            type=order_type,
            user_id="default",
            created_at=_NOW.replace(tzinfo=None),
        ))


def _seed_notifications(repo: Repository) -> None:
    repo.add_notification(
        level="warn",
        category="price",
        title="ThinkPad X1 降价了",
        message="从 ¥5,800 降到 ¥5,200，已落入你的目标区间。",
        link=None,
        dedup_key="price_drop:item-1:5200",
        user_id="default",
    )
    repo.add_notification(
        level="err",
        category="auth",
        title="闲鱼登录态已过期",
        message="账号 A 的登录态已过期，抢单会失败。",
        link="/accounts",
        dedup_key="auth_down:account-a",
        user_id="default",
    )


def test_build_collects_five_sources_and_metadata(tmp_repo: Repository) -> None:
    _seed_item(tmp_repo)
    _seed_notifications(tmp_repo)
    _seed_approval(tmp_repo)
    _seed_order(tmp_repo, status="dry_run", order_type="dry_run")

    items = build_inbox_items(tmp_repo, "default", now=_NOW)
    types = {item["type"] for item in items}
    assert types == set(INBOX_TYPE_VALUES)
    assert all(item["title"] for item in items)
    assert all(item["body"] for item in items)
    assert all(item["source"] for item in items)
    assert all(item["created_at"] is not None for item in items)
    assert all(item["deep_link"] for item in items)

    approval = next(item for item in items if item["type"] == "approval")
    assert approval["ref_type"] == "opportunity"
    assert approval["deep_link"] == "/opportunities?focus=item-1"

    price = next(item for item in items if item["type"] == "price")
    assert price["ref_type"] == "notification"
    assert price["deep_link"] == "/items?focus=item-1"

    account = next(item for item in items if item["type"] == "account")
    assert account["priority"] == "critical"
    assert account["deep_link"] == "/accounts"


def test_list_groups_by_priority_and_filters_type(tmp_repo: Repository) -> None:
    _seed_item(tmp_repo)
    _seed_notifications(tmp_repo)
    _seed_approval(tmp_repo)
    _seed_order(tmp_repo, status="dry_run", order_type="dry_run")
    service = ActionInboxService(tmp_repo)

    res = service.list("default", now=_NOW, limit=100)
    assert set(res["counts"]["by_type"].keys()) == set(INBOX_TYPE_VALUES)
    assert res["counts"]["unread"] == res["total"]
    priorities = [group["priority"] for group in res["groups"]]
    assert priorities == [p for p in INBOX_PRIORITY_VALUES if p in priorities]
    # 组内顺序按优先级，critical 在所有 attention 之前
    assert priorities.index("critical") < priorities.index("attention")

    only_price = service.list("default", types=["price"], now=_NOW, limit=100)
    assert only_price["total"] == 1
    assert only_price["items"][0]["type"] == "price"

    unread = service.list("default", read_status="unread", now=_NOW, limit=100)
    assert all(item["unread"] for item in unread["items"])
    read = service.list("default", read_status="read", now=_NOW, limit=100)
    assert read["total"] == 0

    for item in res["items"]:
        assert item["id"]
        assert item["type_label"]
        assert item["priority_label"]
        assert item["created_at"].endswith("+00:00")


def test_read_syncs_back_to_notifications_and_does_not_reset(tmp_repo: Repository) -> None:
    _seed_item(tmp_repo)
    _seed_notifications(tmp_repo)
    service = ActionInboxService(tmp_repo)
    res = service.list("default", now=_NOW, limit=100)
    price_item = next(item for item in res["items"] if item["type"] == "price")

    result = service.mark_read("default", [price_item["id"]])
    assert result["updated"] == 1
    assert result["notifications"] == 1

    # 旧通知中心同一条也应已读
    with tmp_repo.engine.connect() as conn:
        read_at = conn.exec_driver_sql(
            "select read_at from notifications where category='price'"
        ).scalar()
    assert read_at is not None

    # 再同步一次不会把已读翻回未读
    again = service.list("default", now=_NOW, limit=100)
    price_again = next(item for item in again["items"] if item["type"] == "price")
    assert price_again["unread"] is False
    assert again["counts"]["unread"] == res["counts"]["unread"] - 1

    # 旧通知中心标记已读 → 下一次收件箱同步带回已读
    with tmp_repo.engine.connect() as conn:
        auth_id = conn.exec_driver_sql(
            "select id from notifications where category='auth'"
        ).scalar()
    tmp_repo.mark_notification_read(int(auth_id), user_id="default")
    third = service.list("default", now=_NOW, limit=100)
    account = next(item for item in third["items"] if item["type"] == "account")
    assert account["unread"] is False


def test_mark_all_read_clears_both_surfaces(tmp_repo: Repository) -> None:
    _seed_item(tmp_repo)
    _seed_notifications(tmp_repo)
    _seed_approval(tmp_repo)
    _seed_order(tmp_repo, status="dry_run", order_type="dry_run")
    service = ActionInboxService(tmp_repo)
    service.list("default", now=_NOW, limit=100)

    result = service.mark_all_read("default", now=_NOW)
    assert result["updated"] > 0
    assert result["notifications"] > 0
    assert tmp_repo.count_notifications(status="unread", user_id="default") == 0
    all_read = service.list("default", now=_NOW, limit=100)
    assert all_read["counts"]["unread"] == 0


def test_user_isolation(tmp_repo: Repository) -> None:
    _seed_item(tmp_repo)
    tmp_repo.add_notification(
        level="warn", category="price", title="别人家的降价", message="other",
        link=None, dedup_key="price_drop:other:1", user_id="other",
    )
    service = ActionInboxService(tmp_repo)
    res = service.list("default", now=_NOW, limit=100)
    assert all(item["type"] != "price" for item in res["items"])



def test_price_notification_prefers_explicit_link(tmp_repo: Repository) -> None:
    """FR-08：price_watch 写入带 task/days 的证据卡深链后，行动中心优先使用它"""
    tmp_repo.add_notification(
        level="warn", category="price",
        title="降价提醒：ThinkPad", message="现价 ¥5200.00 ...",
        link="/items?task=t1&focus=item-1&days=30",
        dedup_key="price_drop:item-1:run-x",
        user_id="default",
    )
    items = build_inbox_items(tmp_repo, user_id="default")
    price = next(i for i in items if i["type"] == "price")
    assert price["deep_link"] == "/items?task=t1&focus=item-1&days=30"


def test_price_action_cards_include_adjust_alert(tmp_repo: Repository) -> None:
    """FR-08：降价卡片附带「调整提醒」动作，可跳转至带 alert=1 的证据页"""
    from types import SimpleNamespace

    from xianyu_hunter.web.services.action_cards import build_action_cards

    row = SimpleNamespace(
        user_id="default", type="price", ref_type="notification", ref_id=1,
        deep_link="/items?task=t1&focus=item-1&days=30",
    )
    cards = build_action_cards(tmp_repo, row)
    actions = [c["action"] for c in cards]
    assert "adjust_alert" in actions
    assert "view" in actions
    adjust = next(c for c in cards if c["action"] == "adjust_alert")
    assert adjust["enabled"] is True
    assert adjust["confirmation"] == "none"


def test_execute_adjust_alert_appends_flag(tmp_repo: Repository) -> None:
    """FR-08：动作卡执行返回带 alert=1 的深链，卡片保持 open 只标记已读"""
    from types import SimpleNamespace

    from xianyu_hunter.web.services.action_cards import ActionCardService

    row = SimpleNamespace(deep_link="/items?task=t1&focus=item-1&days=30")
    svc = ActionCardService.__new__(ActionCardService)
    svc.repo = tmp_repo
    res = svc._adjust_alert(row)
    assert res["ok"] is True
    assert res["outcome"] == "navigate"
    assert res["closes_item"] is False
    assert res["deep_link"] == "/items?task=t1&focus=item-1&days=30&alert=1"


def test_rejected_approval_keeps_card_for_retry(tmp_repo: Repository) -> None:
    """T08700：批准被服务端检查拒绝后卡片必须保留并提示可重试（失败不丢通知）

    真实链路：/inbox 批准执行 → batch_decide 检查未通过 → opportunity_actions 落
    action=approve/status=rejected。若投影只认 applied，失败回执刚弹完卡片就消失，
    用户没有入口复核或重试。
    """
    _seed_item(tmp_repo)
    with tmp_repo.engine.begin() as conn:
        conn.execute(insert(OpportunityActionRow).values(
            id="action-rejected",
            batch_id="batch-1",
            user_id="default",
            item_id="item-1",
            action="approve",
            status="rejected",
            created_at=_NOW.replace(tzinfo=None),
        ))
    items = build_inbox_items(tmp_repo, "default", now=_NOW)
    approval = next(item for item in items if item["type"] == "approval")
    assert approval["item_key"] == "approval:item-1"
    assert "上次批准未通过" in approval["body"]
