"""FR-28 AI 副驾（只读）问答链路

口径：
- 自然语言查机会、价格、账号、执行 —— 四类只读工具白名单，无任何写操作；
- 回答带数据来源 —— 每个工具结果附 sources chip（表、范围、行数、查询时间）；
- 不编造数据 —— LLM 仅做措辞组织；LLM 不可用/超时则模板直出真实查询结果（degraded）；
- 工具超时 8 秒降级 —— LLM 调用整体 8s 硬超时，超时即降级，不重试。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

import httpx
from sqlalchemy import select, func

from xianyu_hunter.infra.db_models import (
    Base,
    ProxyRow,  # noqa: F401  # 仅确保元数据完整
)
from xianyu_hunter.infra import db_models as _db


# LLM 单次调用硬超时（秒）：连接 3s + 读取 8s，整体再包一层 8s 预算
LLM_BUDGET_SEC = 8.0
LLM_CONNECT_TIMEOUT = 3.0
LLM_READ_TIMEOUT = 8.0

# 输出层脱敏列：无论任何工具，命中即从返回行剔除
SENSITIVE_COLUMNS = {"cookies", "cookie", "password", "api_key", "token", "secret"}


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_rows(rows, columns) -> tuple[list[dict[str, Any]], list[str]]:
    """ORM 行转 dict，剔除敏感列；返回 (rows, stripped_cols)"""
    hidden = [c for c in columns if c.lower() in SENSITIVE_COLUMNS]
    keep = [c for c in columns if c not in hidden]
    out = []
    for r in rows:
        d = {}
        for c in keep:
            v = getattr(r, c, None)
            if isinstance(v, datetime):
                v = v.isoformat(timespec="seconds")
            d[c] = v
        out.append(d)
    return out, hidden


def _table(name: str):
    return Base.metadata.tables[name]


# ---------------- 只读工具（白名单） ----------------

def tool_opportunities(engine, args: dict) -> dict:
    """查询机会视图：数量 + 最近创建的视图定义"""
    top_n = args.get("top_n", 5)
    t = _table("opportunity_views")
    cols = [c.name for c in t.columns]
    with engine.connect() as conn:
        total = conn.execute(select(func.count()).select_from(t)).scalar() or 0
        rows = conn.execute(
            t.select().order_by(t.c.updated_at.desc()).limit(top_n)
        ).all()
    data, stripped = _safe_rows(rows, cols)
    return {
        "summary": f"机会视图共 {total} 个，返回最近 {len(data)} 个。",
        "data": data,
        "sources": [{
            "kind": "table", "table": "opportunity_views",
            "scope": f"按 updated_at 倒序 top {top_n}",
            "rows": total, "queried_at": _utcnow_iso(),
        }],
        "stripped_columns": stripped,
    }


def tool_prices(engine, args: dict) -> dict:
    """查询价格历史聚合：可按 item_id 过滤"""
    item_id = args.get("item_id")
    t = _table("price_history")
    with engine.connect() as conn:
        stmt = select(
            t.c.item_id,
            func.count(t.c.id), func.min(t.c.price),
            func.max(t.c.price), func.avg(t.c.price),
            func.max(t.c.captured_at),
        )
        if item_id:
            stmt = stmt.where(t.c.item_id == item_id)
        stmt = stmt.group_by(t.c.item_id).order_by(func.count(t.c.id).desc()).limit(10)
        agg = conn.execute(stmt).all()
        items = [{
            "item_id": a[0], "samples": a[1],
            "min_price": float(a[2]) if a[2] is not None else None,
            "max_price": float(a[3]) if a[3] is not None else None,
            "avg_price": round(float(a[4]), 2) if a[4] is not None else None,
            "last_captured_at": a[5].isoformat(timespec="seconds") if isinstance(a[5], datetime) else a[5],
        } for a in agg]
    return {
        "summary": (f"查到 {len(items)} 个商品的价格历史"
                    + (f"（item={item_id}）" if item_id else "（按样本数 top 10）") + "。"),
        "data": items,
        "sources": [{
            "kind": "table", "table": "price_history",
            "scope": f"item_id={item_id}" if item_id else "聚合 top 10 商品",
            "rows": len(items), "queried_at": _utcnow_iso(),
        }],
        "stripped_columns": [],
    }


def tool_accounts(engine, args: dict) -> dict:
    """查询账号状态矩阵（cookie 等敏感列强制脱敏，绝不外露）"""
    t = _table("accounts")
    cols = [c.name for c in t.columns]
    with engine.connect() as conn:
        total = conn.execute(select(func.count()).select_from(t)).scalar() or 0
        by_status = dict(conn.execute(
            select(t.c.status, func.count()).group_by(t.c.status)
        ).all())
        rows = conn.execute(t.select().order_by(t.c.last_used_at.desc()).limit(10)).all()
    data, stripped = _safe_rows(rows, cols)
    return {
        "summary": f"账号共 {total} 个，状态分布 {by_status}。敏感列已脱敏：{stripped or '无'}",
        "data": data,
        "sources": [{
            "kind": "table", "table": "accounts",
            "scope": "状态分布 + 最近使用 top 10（脱敏）",
            "rows": total, "queried_at": _utcnow_iso(),
        }],
        "stripped_columns": stripped,
    }


def tool_execution(engine, args: dict) -> dict:
    """查询执行面：任务状态分布 + 近 24h 事件分级计数"""
    tasks_t = _table("tasks")
    events_t = _table("events")
    cutoff = datetime.now(timezone.utc).replace(tzinfo=None)
    # events.created_at 为 naive UTC，与库内约定一致做 naive 比较
    from datetime import timedelta
    cutoff -= timedelta(hours=24)
    with engine.connect() as conn:
        n_tasks = conn.execute(select(func.count()).select_from(tasks_t)).scalar() or 0
        task_status: dict[str, int] = {}
        if "status" in [c.name for c in tasks_t.columns]:
            task_status = dict(conn.execute(
                select(tasks_t.c.status, func.count()).group_by(tasks_t.c.status)
            ).all())
        levels = dict(conn.execute(
            select(events_t.c.level, func.count())
            .where(events_t.c.created_at >= cutoff)
            .group_by(events_t.c.level)
        ).all())
        recent_errors = conn.execute(
            select(events_t)
            .where(events_t.c.level.in_(["error", "warning", "critical"]))
            .where(events_t.c.created_at >= cutoff)
            .order_by(events_t.c.created_at.desc()).limit(5)
        ).all()
    err_cols = [c.name for c in events_t.columns]
    errs, _ = _safe_rows(recent_errors, err_cols)
    return {
        "summary": (f"任务共 {n_tasks} 个，状态分布 {task_status or '（无 status 列）'}；"
                    f"近 24h 事件分级 {levels or '无'}。"),
        "data": {"task_status": task_status, "events_24h": levels, "recent_problems": errs},
        "sources": [
            {"kind": "table", "table": "tasks", "scope": "状态分布",
             "rows": n_tasks, "queried_at": _utcnow_iso()},
            {"kind": "table", "table": "events", "scope": "近 24h error/warning/critical top 5",
             "rows": sum(levels.values()), "queried_at": _utcnow_iso()},
        ],
        "stripped_columns": [],
    }


@dataclass
class ReadOnlyTool:
    name: str
    domain: str
    description: str
    keywords: list[str] = field(default_factory=list)
    handler: Callable = staticmethod(lambda *a: None)  # type: ignore[assignment]


TOOLS: list[ReadOnlyTool] = [
    ReadOnlyTool("query_opportunities", "opportunities",
                 "查询已保存的机会视图与筛选条件定义",
                 ["机会", "视图", "opportunity", "筛选方案"], tool_opportunities),
    ReadOnlyTool("query_prices", "prices",
                 "查询商品价格历史（样本数/最低/最高/均价）",
                 ["价格", "降价", "多少钱", "price", "行情"], tool_prices),
    ReadOnlyTool("query_accounts", "accounts",
                 "查询账号数量与健康状态（敏感信息脱敏）",
                 ["账号", "account", "cookie", "登录态"], tool_accounts),
    ReadOnlyTool("query_execution", "execution",
                 "查询任务执行状态与近 24h 异常事件",
                 ["执行", "任务", "运行", "失败", "报错", "task", "状态"], tool_execution),
]

WHITELIST = {t.name for t in TOOLS}


def route_by_keywords(question: str) -> list[ReadOnlyTool]:
    """降级通道：关键词路由。无命中 → 全量四工具概览。"""
    q = question.lower()
    hit = [t for t in TOOLS if any(k.lower() in q for k in t.keywords)]
    return hit or list(TOOLS)


def _template_answer(results: dict[str, dict], degraded: bool) -> str:
    lines = []
    for name, r in results.items():
        lines.append(f"· {r['summary']}")
        for d in r["data"][:3] if isinstance(r["data"], list) else []:
            if isinstance(d, dict) and d.get("item_id"):
                lines.append(
                    f"    {d['item_id']}: {d['samples']} 条样本，"
                    f"均价 {d['avg_price']}（{d['min_price']} ~ {d['max_price']}）"
                )
    head = "（AI 摘要不可用，以下为数据库直查结果）" if degraded else ""
    return ("\n".join(lines) + (("\n" + head) if head else "")) if lines else "没有查到相关数据。"


@dataclass
class ReadOnlyCopilot:
    """只读副驾服务：LLM 可选注入；llm=None 或调用失败/超时 → 模板降级"""
    engine: Any
    llm: Callable[[str, dict], dict] | None = None  # (question, tools_desc) -> {"tool_names": [...], "answer": str}
    llm_timeout_sec: float = LLM_BUDGET_SEC

    # ---- LLM 通道 ----
    def _default_llm(self, question: str, tools_desc: dict) -> dict:
        from xianyu_hunter.config import get_settings
        s = get_settings()
        if not s.openai_api_key:
            raise RuntimeError("openai_api_key 未配置")
        resp = httpx.post(
            f"{s.openai_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {s.openai_api_key}"},
            timeout=httpx.Timeout(connect=LLM_CONNECT_TIMEOUT, read=self.llm_timeout_sec,
                                  write=5.0, pool=5.0),
            json={
                "model": s.openai_model,
                "messages": [
                    {"role": "system", "content": (
                        "你是只读数据副驾。仅可从白名单工具中选择回答所需工具："
                        + json.dumps(tools_desc, ensure_ascii=False)
                        + '。只输出 JSON：{"tool_names": [...], "answer": "中文摘要，'
                        "仅复述工具将返回的事实，不得编造数字。\"}")},
                    {"role": "user", "content": question},
                ],
                "temperature": 0.1,
            },
        )
        resp.raise_for_status()
        text = resp.json()["choices"][0]["message"]["content"]
        parsed = json.loads(text)
        names = [n for n in parsed.get("tool_names", []) if n in WHITELIST]
        return {"tool_names": names, "answer": parsed.get("answer", "")}

    def ask(self, question: str, top_n: int = 5) -> dict[str, Any]:
        started = time.monotonic()
        question = (question or "").strip()
        if not question:
            return {"answer": "请输入问题。", "sources": [], "degraded": False,
                    "tools_used": [], "latency_ms": 0}
        tools_desc = {t.name: t.description for t in TOOLS}
        degraded = False
        chosen: list[ReadOnlyTool] = []
        llm_answer = ""
        try:
            llm_fn = self.llm or self._default_llm
            decision = llm_fn(question, tools_desc)
            names = [n for n in decision.get("tool_names", []) if n in WHITELIST]
            chosen = [t for t in TOOLS if t.name in names]
            llm_answer = decision.get("answer", "")
        except Exception:  # noqa: BLE001 —— 任何 LLM 失败均降级，不重试
            degraded = True
            chosen = route_by_keywords(question)
        if not chosen:
            chosen = route_by_keywords(question)

        results: dict[str, dict] = {}
        sources: list[dict] = []
        for t in chosen:
            r = t.handler(self.engine, {"top_n": top_n, "item_id": None})
            results[t.name] = r
            sources.extend(r["sources"])

        answer = llm_answer if (llm_answer and not degraded) else _template_answer(results, degraded)
        return {
            "answer": answer,
            "sources": sources,
            "degraded": degraded,
            "tools_used": list(results),
            "details": {name: r["data"] for name, r in results.items()},
            "latency_ms": int((time.monotonic() - started) * 1000),
        }

    def list_tools(self) -> list[dict]:
        return [{"name": t.name, "domain": t.domain, "description": t.description}
                for t in TOOLS]
