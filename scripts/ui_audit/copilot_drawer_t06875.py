# -*- coding: utf-8 -*-
"""T06875 只读副驾抽屉 UI 实测（FR-28 前端入口）：入口→提问→回答/来源 chip/降级标识 + 窄屏溢出。

载体：scripts/a11y/serve_stub_t06806.py 静态 stub（端口 8023）。
/api/v3/copilot/* 用 Playwright route 拦截，按后端 api_copilot.py + copilot.py 契约
给夹具（sources/queried_at/degraded/details 双形态）；Dashboard 自身数据源与
CircuitStatusBadge 也补齐全形状，避免 stub catch-all 崩页。
判据：①「只读副驾」按钮打开抽屉；②正常提问出回答 + 两个来源 chip + 明细折叠；
③含「降级」的提问返回 degraded=true → 橙色降级 tag + Alert 文案；
④chip 容器 flex-wrap 生效、抽屉体无横向滚动；⑤768/992/1280 无文档级溢出、375 重定向 /m/。
"""
import json
import re
import sys

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8023/xianyu/"
CHROME = "C:/Users/hspcadmin/AppData/Local/ms-playwright/chromium-1255/chrome-win64/chrome.exe"

COPILOT_ANSWER = {
    "answer": "近 24h 有 2 个商品出现降价：itemA 均价 89.0（79~99），itemB 均价 45.5。",
    "sources": [
        {"kind": "table", "table": "price_history", "scope": "聚合 top 10 商品",
         "rows": 46, "queried_at": "2026-12-01T10:00:00+00:00"},
        {"kind": "table", "table": "opportunity_views", "scope": "按 updated_at 倒序 top 5",
         "rows": 4, "queried_at": "2026-12-01T10:00:01+00:00"},
    ],
    "degraded": False,
    "tools_used": ["query_prices", "query_opportunities"],
    "details": {
        "query_prices": [
            {"item_id": "itemA", "samples": 12, "min_price": 79.0, "max_price": 99.0,
             "avg_price": 89.0, "last_captured_at": "2026-12-01T09:30:00"},
            {"item_id": "itemB", "samples": 5, "min_price": 40.0, "max_price": 52.0,
             "avg_price": 45.5, "last_captured_at": "2026-12-01T08:10:00"},
        ],
        "query_opportunities": [
            {"id": 1, "name": "低价捡漏", "updated_at": "2026-11-30T20:00:00"},
        ],
    },
    "latency_ms": 640,
}
COPILOT_DEGRADED = {
    "answer": "· 账号共 3 个，状态分布 {'active': 2, 'invalid': 1}。\n"
              "（AI 摘要不可用，以下为数据库直查结果）",
    "sources": [
        {"kind": "table", "table": "accounts", "scope": "状态分布 + 最近使用 top 10（脱敏）",
         "rows": 3, "queried_at": "2026-12-01T10:05:00+00:00"},
    ],
    "degraded": True,
    "tools_used": ["query_accounts"],
    "details": {"query_accounts": {"status": "3 个账号"}},
    "latency_ms": 8010,
}
COPILOT_TOOLS = {"tools": [
    {"name": "query_opportunities", "domain": "opportunities", "description": "查询已保存的机会视图"},
    {"name": "query_prices", "domain": "prices", "description": "查询商品价格历史"},
    {"name": "query_accounts", "domain": "accounts", "description": "查询账号状态（脱敏）"},
    {"name": "query_execution", "domain": "execution", "description": "查询任务执行与异常事件"},
], "readonly": True}

CIRCUIT_STATUS = {"status": "ok", "circuit": {
    "overall": "closed", "triggered_count": 0, "affected_scopes": [], "sources": [],
    "ramp": {"in_ramp": False, "remaining_sec": 0, "rate_factor": 1.0},
    "generated_at": "2026-11-29T10:00:00"}}

STATS_OVERVIEW = {
    "tasks": {"running": 2, "total": 5, "paused": 1, "stopped": 2},
    "orders": {"pending": 1, "succeeded": 8, "failed": 2, "total": 11},
    "events": {"total": 120}, "evaluation_count": 30,
    "metrics": {"items_discovered": 210, "eval_pass": 30, "notify_failed": 1},
    "db_size": "1.2 MB", "browser_dir": ".browser", "scheduler_running": True,
    "ts": "2026-12-01T10:00:00",
}
HISTOGRAM = {
    "bins": [{"min": 70, "max": 80, "count": 3}, {"min": 80, "max": 90, "count": 7},
             {"min": 90, "max": None, "count": 2}],
    "summary": {"count": 12, "min": 72, "max": 99, "mean": 84.5, "median": 85,
                "p25": 79, "p75": 91,
                "compare": {"yesterday": 86.0, "last7d": 85.2, "last30d": 88.0, "diff_pct": -1.7},
                "task_price_range": None},
    "scope": {"mode": "all", "task_id": None, "label": "全部任务"}, "mode": "all",
}
TREND = {"metric": "orders_total", "range_hours": 24,
         "series": [{"ts": "2026-12-01T0%d:00:00" % i, "value": i * 2, "count": i} for i in range(6)],
         "summary": {"min": 0, "max": 10, "avg": 5.0, "current": 10}}
TODAY = {
    "today": {"orders": 3, "events": 17, "succeeded": 2, "failed": 1},
    "alerts": {"failed_orders": [], "timeout_pending": [], "low_evaluations": [],
               "counts": {"failed": 0, "timeout": 0, "low_eval": 0}},
    "ts": "2026-12-01T10:00:00",
}
FUNNEL = {
    "range_days": 30, "generated_at": "2026-12-01T10:00:00",
    "stages": [
        {"key": "discovered", "label": "发现商品", "count": 210, "pct_of_first": 100.0, "pct_of_prev": 100.0},
        {"key": "evaluated", "label": "完成评估", "count": 150, "pct_of_first": 71.4, "pct_of_prev": 71.4},
        {"key": "passed", "label": "评估通过", "count": 30, "pct_of_first": 14.3, "pct_of_prev": 20.0},
    ],
    "metrics": {"hit_rate": 0.2, "false_positive_rate": 0.1, "conversion_rate": 0.5, "overall_rate": 0.038},
}
BUSINESS_KPI = {"kpis": [], "range_days": 30, "generated_at": "2026-12-01T10:00:00"}
EVENTS_RECENT = {"events": [{"type": "price_drop", "created_at": "2026-12-01T09:00:00",
                             "message": "itemA 降价 79.0", "score": 0.8}]}
# MainLayout 守卫：authApi.getMe().logged_in===true 才渲染子路由（否则跳 /login?redirect=）
AUTH_ME = {"logged_in": True, "nick": "审计账号", "user_id": "u_audit", "avatar": None}

log = []


def handle_copilot(route):
    req = route.request
    url = req.url.split("?")[0]
    if url.endswith("/ask"):
        body = json.loads(req.post_data or "{}")
        ans = COPILOT_DEGRADED if "降级" in body.get("question", "") else COPILOT_ANSWER
        log.append(f"ASK q={body.get('question', '')[:12]}")
    else:
        ans = COPILOT_TOOLS
        log.append("TOOLS")
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps(ans, ensure_ascii=False))


def handle_dashboard(route):
    url = route.request.url.split("?")[0]
    if url.endswith("/api/auth/me"):
        body = AUTH_ME
    elif url.endswith("/api/stats"):
        body = STATS_OVERVIEW
    elif url.endswith("/api/stats/business-kpi"):
        body = BUSINESS_KPI
    elif url.endswith("/api/stats/today"):
        body = TODAY
    elif url.endswith("/api/stats/eval-funnel"):
        body = FUNNEL
    elif url.endswith("/api/stats/trend") or url.endswith("/api/stats/price-trend"):
        body = TREND
    elif url.endswith("/api/events/recent"):
        body = EVENTS_RECENT
    elif url.endswith("/api/prices/histogram"):
        body = HISTOGRAM
    elif url.endswith("/api/v3/circuit/status"):
        body = CIRCUIT_STATUS
    else:
        body = {"items": [], "count": 0, "total": 0}
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps(body, ensure_ascii=False))


def overflow(page):
    return page.evaluate(
        "() => { const d = document.documentElement;"
        " return { scrollW: d.scrollWidth, innerW: window.innerWidth } }")


def dismiss_tour(pg):
    pg.evaluate("""() => {
      document.querySelectorAll('[class*="ant-tour"]').forEach((el) => el.remove());
    }""")


def open_drawer_and_ask(pg, question):
    dismiss_tour(pg)
    pg.get_by_text("只读副驾", exact=True).first.click()
    pg.wait_for_selector("[data-testid='copilot-drawer']", timeout=10000)
    pg.fill("input[aria-label='副驾问题']", question)
    pg.locator("[data-testid='copilot-drawer']").get_by_role(
        "button", name=re.compile(r"提\s*问")).click()
    pg.wait_for_selector("[data-testid='copilot-answer-block']", timeout=8000)


failures = []
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=CHROME)
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    # Playwright 后注册者优先：先挂通配，再挂 copilot 精确拦截
    ctx.route("**/api/**", handle_dashboard)
    ctx.route("**/api/v3/copilot/**", handle_copilot)
    page = ctx.new_page()
    page.goto(BASE, wait_until="networkidle")

    if page.query_selector(".ant-result"):
        failures.append("ErrorBoundary (.ant-result) 出现，驾驶舱渲染失真")

    # ① 入口 + ② 正常提问：回答、双来源 chip、明细折叠
    open_drawer_and_ask(page, "最近哪些商品降价了")
    drawer_text = page.locator("[data-testid='copilot-answer-block']").inner_text()
    for needle in ["itemA 均价 89.0", "price_history · 46 行", "opportunity_views · 4 行",
                   "工具：query_prices、query_opportunities · 耗时 640ms"]:
        if needle not in drawer_text:
            failures.append(f"回答区缺少内容: {needle}")
    if page.locator("[data-testid='copilot-source-price_history']").count() != 1:
        failures.append("price_history 来源 chip 未渲染")
    page.get_by_text("数据来源明细 · query_prices").click()
    page.wait_for_timeout(300)
    if "itemA" not in page.locator(".ant-drawer-body").inner_text():
        failures.append("明细折叠展开后未见 itemA 行")
    # chip Tooltip 悬停呈现查询时间（第一个 tooltip 可能是入口按钮 tip，取最新浮出的那个）
    page.hover("[data-testid='copilot-source-price_history']")
    page.wait_for_timeout(600)
    tips = page.locator(".ant-tooltip:not(.ant-tooltip-hidden) .ant-tooltip-inner")
    tip = ""
    for i in range(tips.count()):
        tip += tips.nth(i).inner_text()
    for needle in ["price_history", "聚合 top 10 商品", "46", "2026"]:
        if needle not in tip:
            failures.append(f"chip Tooltip 缺少字段: {needle}（实际: {tip[:60]}）")

    # ④ chip 容器换行 + 抽屉体无横向滚动
    wrap = page.evaluate(
        "() => { const el = document.querySelector('[data-testid=\"copilot-sources\"]');"
        " return getComputedStyle(el).flexWrap }")
    if wrap != "wrap":
        failures.append(f"chip 容器 flex-wrap 未生效: {wrap}")
    body_h = page.evaluate(
        "() => { const el = document.querySelector('.ant-drawer-body');"
        " return { sw: el.scrollWidth, cw: el.clientWidth } }")
    if body_h["sw"] > body_h["cw"]:
        failures.append(f"抽屉体横向溢出: scrollWidth={body_h['sw']} > clientWidth={body_h['cw']}")

    # ③ 降级提问：橙色 tag + Alert 文案 + dict 形态明细
    page.locator(".ant-drawer-close").click()
    page.wait_for_timeout(400)
    open_drawer_and_ask(page, "账号情况（降级演示）")
    dtext = page.locator("[data-testid='copilot-answer-block']").inner_text()
    if "AI 摘要不可用，以下为数据库直查结果" not in dtext:
        failures.append("降级 Alert 文案未呈现")
    if "降级" not in dtext:
        failures.append("降级橙色 tag 未呈现")
    if page.locator("[data-testid='copilot-source-accounts']").count() != 1:
        failures.append("accounts 来源 chip 未渲染")

    # ⑤ 窄屏溢出审计（<768 由 App.tsx 规格化重定向 /m/）
    for w in (768, 992, 1280):
        page.set_viewport_size({"width": w, "height": 900})
        page.wait_for_timeout(500)
        ov = overflow(page)
        if ov["scrollW"] > ov["innerW"]:
            failures.append(f"窄屏溢出 @{w}px: scrollWidth={ov['scrollW']} > innerWidth={ov['innerW']}")

    page.screenshot(path="scripts/a11y/out/copilot_drawer_t06875.png")
    page.set_viewport_size({"width": 375, "height": 812})
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_timeout(1200)
    if "/xianyu/m/" not in page.url:
        failures.append(f"375px 未按规格重定向移动版，实际 URL: {page.url}")
    browser.close()

print("API 调用序列:", " | ".join(log))
print("RESULT:", "PASS" if not failures else "FAIL")
for f in failures:
    print(" -", f)
sys.exit(0 if not failures else 1)
