"""FR-30 联动：副驾提案意图生成（T06881）测试

覆盖验收：
- 三类自然语言意图各生成一条 pending 提案（配置修改/任务暂停/商品演练）
- 生成阶段不写配置、不暂停任务、不建 dry_run 订单
- 无 LLM 环境可用；只读问答不回退
- REST 只返回令牌给生成响应，详情不含令牌；副驾不提供 confirm 通道
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xianyu_hunter.infra.db_models import ItemRow, ProposalRow, TaskRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.copilot import (
    PROPOSAL_WHITELIST,
    ProposalCopilot,
    ReadOnlyCopilot,
    extract_proposal_intent,
)
from xianyu_hunter.modules.proposal import ProposalEngine
from xianyu_hunter.web.routes.api_copilot import router as copilot_router
from xianyu_hunter.web.routes.api_proposals import router as proposals_router

CONFIG_TEXT = """\
server:
  port: 8001
eval:
  pass_score: 60
"""


def _failing_llm(question, tools_desc):
    raise RuntimeError("llm down")


@pytest.fixture()
def env(tmp_path, monkeypatch):
    repo = Repository(db_path=str(tmp_path / "fr30-copilot.db"))
    cfg = tmp_path / "config.yaml"
    cfg.write_text(CONFIG_TEXT, encoding="utf-8")
    proposal_engine = ProposalEngine(repo, cfg)

    # 隔离真实全局配置热更新与全量校验，专注提案生成契约
    import xianyu_hunter.web.routes.api_config as api_config
    import xianyu_hunter.infra.yaml_config as yaml_config
    monkeypatch.setattr(api_config, "_validate", lambda data: {"ok": True, "errors": []})
    monkeypatch.setattr(yaml_config, "reload_config", lambda: None)

    readonly = ReadOnlyCopilot(repo.engine, llm=_failing_llm)
    return repo, cfg, proposal_engine, ProposalCopilot(readonly, proposal_engine)


def _proposal_rows(repo):
    with repo.engine.connect() as conn:
        return conn.execute(ProposalRow.__table__.select()).mappings().all()


# ---------------- 关键词降级与三类意图 ----------------

def test_intent_router_recognizes_three_kinds_without_llm() -> None:
    assert extract_proposal_intent("把配置 eval.pass_score 改为 70").kind == "config_change"
    assert extract_proposal_intent("暂停任务 task-1").kind == "task_pause"
    assert extract_proposal_intent("对商品 item-1、item-2 发起演练").kind == "dry_run"
    assert extract_proposal_intent("最近价格怎么样") is None


def test_config_intent_generates_pending_without_write(env) -> None:
    repo, cfg, _engine, copilot = env
    before = cfg.read_text(encoding="utf-8")
    r = copilot.ask("把配置 eval.pass_score 改为 70", user_id="default")
    assert r["requires_confirmation"] is True
    assert r["intent"] == "propose_config_change"
    proposal = r["proposal"]
    assert proposal["status"] == "pending"
    assert proposal["diff"][0]["path"] == "eval.pass_score"
    assert cfg.read_text(encoding="utf-8") == before
    assert _proposal_rows(repo)[0]["status"] == "pending"


def test_task_pause_intent_generates_pending_and_keeps_running(env) -> None:
    repo, _cfg, _engine, copilot = env
    with repo.engine.begin() as conn:
        conn.execute(TaskRow.__table__.insert().values(
            id="task-1", name="测试任务", keyword="手机", status="running",
            user_id="default",
        ))
    r = copilot.ask("暂停任务 task-1", user_id="default")
    assert r["requires_confirmation"] is True
    assert r["intent"] == "propose_task_pause"
    assert r["proposal"]["status"] == "pending"
    with repo.engine.connect() as conn:
        task = conn.execute(TaskRow.__table__.select().where(
            TaskRow.id == "task-1")).mappings().first()
    assert task["status"] == "running"  # 未确认，任务仍在跑


def test_dry_run_intent_generates_pending_and_creates_no_orders(env) -> None:
    repo, _cfg, _engine, copilot = env
    with repo.engine.begin() as conn:
        for iid in ("item-1", "item-2"):
            conn.execute(ItemRow.__table__.insert().values(
                id=iid, task_id="task-1", title=f"商品{iid}", price=100.0,
                user_id="default",
            ))
    r = copilot.ask("对商品 item-1、item-2 发起演练", user_id="default")
    assert r["requires_confirmation"] is True
    assert r["intent"] == "propose_dry_run"
    assert r["proposal"]["status"] == "pending"
    from xianyu_hunter.infra.db_models import OrderRow
    with repo.engine.connect() as conn:
        assert conn.execute(OrderRow.__table__.select()).mappings().all() == []


# ---------------- 无 LLM / 只读不回退 ----------------

def test_readonly_question_still_degrades_and_returns_sources(env) -> None:
    _repo, _cfg, _engine, copilot = env
    r = copilot.ask("最近价格怎么样", user_id="default")
    assert r["proposal"] is None
    assert r["requires_confirmation"] is False
    assert r["degraded"] is True
    assert r["sources"] and all("table" in s for s in r["sources"])


def test_proposal_tools_are_layered_from_readonly_tools() -> None:
    assert PROPOSAL_WHITELIST == {
        "propose_config_change", "propose_task_pause", "propose_dry_run",
    }


# ---------------- REST ----------------

@pytest.fixture()
def app_with_container(env):
    repo, _cfg, proposal_engine, copilot = env
    app = FastAPI()
    app.include_router(copilot_router)
    app.include_router(proposals_router)

    class _C:
        pass
    c = _C()
    c.engine = repo.engine
    c.repo = repo
    c.proposal_engine = proposal_engine
    c.copilot = copilot
    app.state.container = c
    return app


def test_api_ask_pause_returns_proposal_and_token_once(app_with_container, env) -> None:
    repo, _cfg, _engine, _copilot = env
    with repo.engine.begin() as conn:
        conn.execute(TaskRow.__table__.insert().values(
            id="task-api", name="API 任务", keyword="手机", status="running",
            user_id="default",
        ))
    client = TestClient(app_with_container)
    body = client.post("/api/v3/copilot/ask", json={"question": "暂停任务 task-api"}).json()
    assert body["requires_confirmation"] is True
    assert body["proposal"]["status"] == "pending"
    pid = body["proposal"]["proposal_id"]
    assert body["proposal"]["confirm_token"]
    # 详情不返回令牌；副驾没有 confirm 调用
    detail = client.get(f"/api/v3/proposals/{pid}").json()
    assert "confirm_token" not in detail
    with repo.engine.connect() as conn:
        task = conn.execute(TaskRow.__table__.select().where(
            TaskRow.id == "task-api")).mappings().first()
    assert task["status"] == "running"


def test_api_tools_keeps_readonly_and_lists_proposal_tools(app_with_container) -> None:
    body = TestClient(app_with_container).get("/api/v3/copilot/tools").json()
    assert body["readonly"] is True
    assert body["proposal_enabled"] is True
    assert {t["name"] for t in body["proposal_tools"]} == PROPOSAL_WHITELIST
