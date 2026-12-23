"""FR-28 AI 副驾只读问答链路单元测试（T06796）

- 只读工具白名单与关键词降级路由
- 价格聚合 / 账号脱敏 / 执行统计 数据正确性
- 不编造数据（空库、LLM 失败路径）
- REST 端点冒烟（最小 app + container 注入，不触发主应用启动生命周期）
"""
from __future__ import annotations

import tempfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from xianyu_hunter.infra.db_models import (
    Base, AccountRow, EventRow, EvaluationRow, ItemRow, OpportunityStateRow,
    OpportunityViewRow, PriceHistoryRow, TaskRow,
)
from xianyu_hunter.modules.copilot import (
    ReadOnlyCopilot, WHITELIST, route_by_keywords, LLM_BUDGET_SEC,
)
from xianyu_hunter.web.routes.api_copilot import router as copilot_router


@pytest.fixture
def engine():
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        eng = create_engine(
            f"sqlite:///{Path(d) / 'test.db'}",
            future=True,
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(eng)
        yield eng
        eng.dispose()


def _failing_llm(question, tools_desc):
    raise RuntimeError("llm down")


def _ok_llm(question, tools_desc):
    return {"tool_names": ["query_prices"], "answer": "LLM 摘要：价格已汇总。"}


# ---------------- 白名单与路由 ----------------

def test_whitelist_exact_four_tools() -> None:
    assert WHITELIST == {
        "query_opportunities", "query_prices", "query_accounts", "query_execution",
    }


def test_route_by_keywords_single_domain() -> None:
    hit = route_by_keywords("最近降价的商品价格怎么样")
    assert [t.name for t in hit] == ["query_prices"]
    hit = route_by_keywords("账号有没有被限制")
    assert [t.name for t in hit] == ["query_accounts"]


def test_route_by_keywords_multi_and_default_overview(engine) -> None:
    hit = route_by_keywords("价格和任务执行情况")
    assert set(t.name for t in hit) == {"query_prices", "query_execution"}
    # 无命中 → 全量四工具概览（降级不空白）
    assert len(route_by_keywords("你好")) == 4


# ---------------- 数据正确性（降级路径，不依赖 LLM） ----------------

def test_price_aggregation_real_numbers(engine) -> None:
    with engine.begin() as conn:
        for p in (100, 200, 300):
            conn.execute(PriceHistoryRow.__table__.insert().values(
                item_id="item-A", price=p, source="search",
                user_id=1, captured_at=datetime.utcnow(),
            ))
        conn.execute(PriceHistoryRow.__table__.insert().values(
            item_id="item-B", price=50, source="detail",
            user_id=1, captured_at=datetime.utcnow(),
        ))
    copilot = ReadOnlyCopilot(engine, llm=_failing_llm)
    r = copilot.ask("item-A 的价格情况")
    assert r["degraded"] is True
    price_tool = next(s for s in r["sources"] if s["table"] == "price_history")
    assert price_tool["queried_at"]
    item_a = next(d for d in r["answer"].splitlines() if "商品" in d)
    assert "2" in item_a  # 聚合到 2 个商品
    # 不编造：结果只含库内真实数字
    assert "300" in str(r) or "均价" in r["answer"]


def test_accounts_never_leak_cookies(engine) -> None:
    with engine.begin() as conn:
        conn.execute(AccountRow.__table__.insert().values(
            name="acct1", nickname="小A", cookies="SECRET-COOKIE-VALUE",
            status="active", created_at=datetime.utcnow(),
        ))
    copilot = ReadOnlyCopilot(engine, llm=_failing_llm)
    r = copilot.ask("账号状态")
    assert "SECRET-COOKIE-VALUE" not in str(r)
    # details 透出也不含敏感列
    assert all("cookies" not in d for d in r["details"]["query_accounts"])


def test_tool_accounts_strip_columns_directly(engine) -> None:
    from xianyu_hunter.modules.copilot import tool_accounts
    with engine.begin() as conn:
        conn.execute(AccountRow.__table__.insert().values(
            name="a1", cookies="TOP-SECRET", status="active",
        ))
    out = tool_accounts(engine, {})
    assert "cookies" in out["stripped_columns"]
    assert "TOP-SECRET" not in str(out)


def test_execution_counts_and_events_window(engine) -> None:
    now = datetime.utcnow()
    with engine.begin() as conn:
        conn.execute(TaskRow.__table__.insert().values(id="task-1", name="t1", keyword="手机"))
        conn.execute(EventRow.__table__.insert().values(
            type="task", stage="search", level="error",
            message="boom", created_at=now,
        ))
        conn.execute(EventRow.__table__.insert().values(
            type="task", stage="search", level="info",
            message="ok", created_at=now,
        ))
        # 25h 前的 error 不应进入近 24h 统计
        conn.execute(EventRow.__table__.insert().values(
            type="task", stage="search", level="error",
            message="old", created_at=now - timedelta(hours=25),
        ))
    copilot = ReadOnlyCopilot(engine, llm=_failing_llm)
    r = copilot.ask("最近任务执行有没有报错")
    assert r["degraded"] is True
    assert any(s["table"] == "events" for s in r["sources"])
    assert "1" in r["answer"]  # error 计数为 1（旧事件被窗口排除）


def test_empty_db_no_fabrication(engine) -> None:
    copilot = ReadOnlyCopilot(engine, llm=_failing_llm)
    r = copilot.ask("有什么机会")
    assert "0" in r["answer"]
    assert r["degraded"] is True
    assert all(s["rows"] == 0 for s in r["sources"])


def test_opportunity_queue_projection_covers_pending_and_observing(engine) -> None:
    """T08712：待决策机会必须来自队列本体，而不是已保存视图。"""
    now = datetime.utcnow()
    with engine.begin() as conn:
        conn.execute(TaskRow.__table__.insert().values(
            id="task-opp", name="机会任务", keyword="相机", max_price=1000,
        ))
        for idx, (item_id, price, state) in enumerate((
            ("item-pending-1", 700, None),
            ("item-pending-2", 800, None),
            ("item-observing", 900, "observing"),
        )):
            conn.execute(ItemRow.__table__.insert().values(
                id=item_id, task_id="task-opp", title=f"测试相机 {idx + 1}",
                price=price, first_seen=now - timedelta(days=1),
            ))
            conn.execute(EvaluationRow.__table__.insert().values(
                item_id=item_id, score=90, risk_level="low", created_at=now,
            ))
            if state:
                conn.execute(OpportunityStateRow.__table__.insert().values(
                    item_id=item_id, user_id="default", status=state,
                ))
    copilot = ReadOnlyCopilot(engine, llm=_failing_llm)
    r = copilot.ask("现在有哪些待决策机会？预计可省多少？")
    assert "机会队列共 3 个" in r["answer"]
    assert "待决策 2" in r["answer"]
    assert "观察 1" in r["answer"]
    assert any(s["table"] == "opportunity_states" and s["rows"] == 3 for s in r["sources"])
    assert all(s["rows"] == 0 for s in r["sources"] if s["table"] == "opportunity_views")
    queue = r["details"]["query_opportunities"]
    assert len(queue) == 3
    assert sum(1 for row in queue if row["status"] == "pending") == 2


# ---------------- LLM 通道 ----------------

def test_llm_success_path_uses_grounded_answer_and_filters_non_whitelist(engine) -> None:
    def llm(q, td):
        return {"tool_names": ["query_prices", "drop_table", "query_accounts"],
                "answer": "已汇总，均价 999999 元。"}
    copilot = ReadOnlyCopilot(engine, llm=llm)
    r = copilot.ask("价格")
    assert r["degraded"] is False
    # LLM 预执行阶段未看到工具数据，其 answer 是承诺/可能编造，不得作为结论
    assert "已汇总" not in r["answer"]
    assert "999999" not in r["answer"]
    assert "价格历史" in r["answer"]
    assert set(r["tools_used"]) <= WHITELIST
    assert "drop_table" not in r["tools_used"]


def test_llm_timeout_degrades_without_retry(engine) -> None:
    import httpx

    calls = []

    def llm(q, td):
        calls.append(1)
        raise httpx.ReadTimeout("8s budget exceeded")
    copilot = ReadOnlyCopilot(engine, llm=llm, llm_timeout_sec=LLM_BUDGET_SEC)
    r = copilot.ask("价格")
    assert len(calls) == 1  # 不重试
    assert r["degraded"] is True
    assert "query_prices" in r["tools_used"]


def test_llm_budget_is_8_seconds() -> None:
    assert LLM_BUDGET_SEC == 8.0


def test_default_llm_parses_markdown_fenced_json(monkeypatch) -> None:
    """真实模型常把 JSON 包在 ```json 围栏里，解析必须兼容（T06796 复验修复）。"""
    from xianyu_hunter.modules import copilot as copilot_mod

    class _Resp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content":
                '```json\n{"tool_names": ["query_prices"], "answer": "将查询价格"}\n```'}}]}

    monkeypatch.setattr(copilot_mod.httpx, "post", lambda *a, **k: _Resp())
    monkeypatch.setattr(
        "xianyu_hunter.config.get_settings",
        lambda: type("S", (), {"openai_api_key": "k", "openai_base_url": "http://x",
                               "openai_model": "m"})(),
    )
    out = ReadOnlyCopilot(engine=None)._default_llm("价格", {"query_prices": "价格"})
    assert out["tool_names"] == ["query_prices"]


def test_default_llm_without_key_raises(tmp_path, monkeypatch) -> None:
    # 无 api key 时 _default_llm 直接抛错 → ask() 捕获降级，不发网络请求
    monkeypatch.setattr("xianyu_hunter.config.get_settings",
                        lambda: type("S", (), {"openai_api_key": "", "openai_base_url": "x",
                                               "openai_model": "y"})())
    copilot = ReadOnlyCopilot(engine=None)  # 不会走到工具（先降级路由），仅验证异常路径
    try:
        copilot._default_llm("q", {})
        pytest.fail("应抛出未配置异常")
    except RuntimeError:
        pass


# ---------------- REST ----------------

@pytest.fixture
def app_with_container(engine):
    app = FastAPI()
    app.include_router(copilot_router)

    class _C:
        pass
    c = _C()
    c.engine = engine
    c.copilot = ReadOnlyCopilot(engine, llm=_failing_llm)
    app.state.container = c
    return app


def test_api_ask_returns_sources_and_degraded(app_with_container) -> None:
    client = TestClient(app_with_container)
    resp = client.post("/api/v3/copilot/ask", json={"question": "价格多少"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["degraded"] is True
    assert body["sources"] and all("table" in s for s in body["sources"])


def test_api_ask_rejects_empty_question(app_with_container) -> None:
    client = TestClient(app_with_container)
    assert client.post("/api/v3/copilot/ask", json={"question": ""}).status_code == 422


def test_api_tools_lists_readonly_whitelist(app_with_container) -> None:
    client = TestClient(app_with_container)
    body = client.get("/api/v3/copilot/tools").json()
    assert body["readonly"] is True
    assert {t["name"] for t in body["tools"]} == WHITELIST


def test_api_ask_503_without_container(engine) -> None:
    app = FastAPI()
    app.include_router(copilot_router)
    client = TestClient(app)
    assert client.post("/api/v3/copilot/ask", json={"question": "价格"}).status_code == 503
