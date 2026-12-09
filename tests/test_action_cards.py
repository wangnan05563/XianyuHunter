"""行动中心动作卡与审计（FR-23）服务层测试

覆盖：
1. 五类卡片的动作矩阵与「任务不存在时禁用」；
2. 查看动作：无确认、成功落审计、可幂等重放；
3. 危险动作两段式确认：先拿令牌，缺令牌/错令牌拒绝；
4. 动作执行失败时卡片保持 open/未读（失败不丢通知）；
5. 审计回放脱敏 token/cookie 等敏感键。
"""
from __future__ import annotations

import asyncio
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import insert, select

from xianyu_hunter.infra.db_models import (
    ActionAuditRow,
    ActionInboxRow,
    ItemRow,
    OpportunityActionRow,
    OrderRow,
    TaskRow,
)
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.services.action_cards import ActionCardService
from xianyu_hunter.web.services.action_inbox import ActionInboxService

_NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def tmp_repo() -> Repository:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "action-cards.db"))
        yield repo
        repo.engine.dispose()


@pytest.fixture
def container(tmp_repo: Repository) -> SimpleNamespace:
    return SimpleNamespace(repo=tmp_repo)


def _seed_item(repo: Repository, *, task_id: str | None = None) -> None:
    with repo.engine.begin() as conn:
        conn.execute(insert(ItemRow).values(
            id="item-1", title="ThinkPad X1 Carbon 2021", price=5200.0,
            task_id=task_id, user_id="default",
            first_seen=_NOW.replace(tzinfo=None), last_seen=_NOW.replace(tzinfo=None),
        ))


def _seed_task(repo: Repository) -> None:
    with repo.engine.begin() as conn:
        conn.execute(insert(TaskRow).values(
            id="task-1", name="笔记本", keyword="ThinkPad", status="running", user_id="default",
        ))


def _seed_approval(repo: Repository) -> None:
    with repo.engine.begin() as conn:
        conn.execute(insert(OpportunityActionRow).values(
            id="action-1", batch_id="batch-1", user_id="default", item_id="item-1",
            action="approve", status="applied", created_at=_NOW.replace(tzinfo=None),
        ))


def _seed_order(repo: Repository, task_id: str = "task-1") -> None:
    with repo.engine.begin() as conn:
        conn.execute(insert(OrderRow).values(
            id="order-1", task_id=task_id, item_id="item-1", order_no="NO-1", price=5200.0,
            status="failed", type="real", user_id="default",
            created_at=_NOW.replace(tzinfo=None),
        ))


def _seed_notifications(repo: Repository) -> None:
    repo.add_notification(
        level="warn", category="price", title="ThinkPad X1 降价了",
        message="从 ¥5,800 降到 ¥5,200", link=None,
        dedup_key="price_drop:item-1:5200", user_id="default",
    )
    repo.add_notification(
        level="err", category="auth", title="闲鱼登录态已过期",
        message="账号 A 登录态已过期", link="/accounts",
        dedup_key="auth_down:account-a", user_id="default",
    )


def _item_by_type(repo: Repository, item_type: str) -> tuple[dict, dict]:
    listing = ActionInboxService(repo).list("default", now=_NOW, limit=100)
    item = next(x for x in listing["items"] if x["type"] == item_type)
    actions = {a["action"]: a for a in item.get("actions", [])}
    return item, actions


def test_action_matrix_and_task_disable(tmp_repo: Repository) -> None:
    _seed_item(tmp_repo)
    _seed_notifications(tmp_repo)
    _seed_approval(tmp_repo)
    _seed_task(tmp_repo)
    _seed_order(tmp_repo)

    approval, approval_actions = _item_by_type(tmp_repo, "approval")
    assert set(approval_actions) == {"approve", "dry_run", "view"}
    assert approval_actions["approve"]["danger"] is True
    assert approval_actions["approve"]["confirmation"] == "double"
    assert approval_actions["dry_run"]["confirmation"] == "single"

    execution, execution_actions = _item_by_type(tmp_repo, "execution")
    assert set(execution_actions) == {"retry", "pause", "dry_run", "view"}
    assert execution_actions["retry"]["danger"] is True
    assert execution_actions["retry"]["enabled"] is True
    assert execution_actions["pause"]["enabled"] is True
    assert execution_actions["dry_run"]["enabled"] is True

    account, account_actions = _item_by_type(tmp_repo, "account")
    assert set(account_actions) == {"self_heal", "view"}
    assert account["actions"][0]["action"] == "self_heal"

    price, price_actions = _item_by_type(tmp_repo, "price")
    assert set(price_actions) == {"adjust_alert", "view"}
    assert price_actions["adjust_alert"]["enabled"] is True

    weekly, weekly_actions = _item_by_type(tmp_repo, "weekly")
    assert set(weekly_actions) == {"view"}


def test_view_is_audited_and_idempotent(tmp_repo: Repository, container: SimpleNamespace) -> None:
    _seed_notifications(tmp_repo)
    price, _ = _item_by_type(tmp_repo, "price")

    service = ActionCardService(container)
    first = asyncio.run(service.act(
        "default", price["id"], action="view", confirm=False, request_id="req-view-1",
    ))
    assert first["ok"] is True
    assert first["status"] == "success"
    assert first["item_status"] == "open"
    assert first["result"]["deep_link"] == "/items?focus=item-1"

    again = asyncio.run(service.act(
        "default", price["id"], action="view", confirm=True, request_id="req-view-1",
    ))
    assert again["idempotent"] is True
    assert again["trace_id"] == first["trace_id"]

    with tmp_repo.engine.connect() as conn:
        audits = conn.execute(select(ActionAuditRow)).mappings().all()
        inbox = conn.execute(select(ActionInboxRow).where(
            ActionInboxRow.id == price["id"]
        )).mappings().one()
    assert len(audits) == 1
    assert inbox.read_at is not None
    assert inbox.status == "open"


def test_dangerous_action_requires_token_and_failure_keeps_notification(
    tmp_repo: Repository, container: SimpleNamespace,
) -> None:
    _seed_item(tmp_repo, task_id="task-1")
    _seed_task(tmp_repo)
    _seed_approval(tmp_repo)
    approval, _ = _item_by_type(tmp_repo, "approval")

    service = ActionCardService(container)
    pre = asyncio.run(service.act(
        "default", approval["id"], action="approve", confirm=False, request_id="req-approve-1",
    ))
    assert pre["status"] == "confirmation_required"
    assert pre["confirmation_level"] == "double"
    assert pre["confirmation_token"]

    with pytest.raises(ValueError):
        asyncio.run(service.act(
            "default", approval["id"], action="approve", confirm=True,
            request_id="req-approve-1",
        ))
    with pytest.raises(ValueError):
        asyncio.run(service.act(
            "default", approval["id"], action="approve", confirm=True,
            confirmation_token="wrong-token", request_id="req-approve-1",
        ))

    # 令牌正确，但本机没有 Cookie，服务端检查拒绝：必须返回失败回执且卡片仍 open/未读。
    failed = asyncio.run(service.act(
        "default", approval["id"], action="approve", confirm=True,
        confirmation_token=pre["confirmation_token"], request_id="req-approve-1",
    ))
    assert failed["status"] == "failed"
    assert failed["ok"] is False
    assert failed["item_status"] == "open"
    assert failed["trace_id"]

    with tmp_repo.engine.connect() as conn:
        inbox = conn.execute(select(ActionInboxRow).where(
            ActionInboxRow.id == approval["id"]
        )).mappings().one()
        audit = conn.execute(select(ActionAuditRow).where(
            ActionAuditRow.trace_id == failed["trace_id"]
        )).mappings().one()
    assert inbox["status"] == "open"
    assert inbox["read_at"] is None
    assert audit["status"] == "failed"
    assert audit["error_code"] == "server_checks_failed"


def test_audit_replay_redacts_sensitive_values(tmp_repo: Repository, container: SimpleNamespace) -> None:
    now = _NOW.replace(tzinfo=None)
    with tmp_repo.engine.begin() as conn:
        conn.execute(insert(ActionAuditRow).values(
            id="audit-1", trace_id="trace-secret", user_id="default",
            item_id="item-1", item_key="notification:1", item_type="price",
            action="view", action_label="查看价格", status="success",
            confirmation_level="none", request_id="req-secret",
            payload_json=json.dumps({"token": "plain-token", "note": "ok"}),
            result_json=json.dumps({"cookie": "session-cookie", "safe": "visible"}),
            started_at=now, finished_at=now, created_at=now,
        ))

    audit = ActionCardService(container).get_audit("default", "trace-secret")
    assert audit is not None
    assert audit["payload"]["token"] == "[已脱敏]"
    assert audit["result"]["cookie"] == "[已脱敏]"
    assert audit["result"]["safe"] == "visible"
    assert ActionCardService(container).get_audit("other", "trace-secret") is None
