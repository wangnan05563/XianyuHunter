# -*- coding: utf-8 -*-
"""T06867 代理池面板 UI 实测（FR-18）：窄屏溢出 + 数据渲染 + 重置全链。

载体：scripts/a11y/serve_stub_t06806.py 静态 stub（端口 8023）。
/api/v3/proxy-pool/* 用 Playwright route 拦截返回「与后端契约同形状」的夹具
（键名取自 proxy_pool.get_stats / domain_rate_limiter.list_rules+stats 真实实现），
并让 cooldown/reset 生效后 cooldowns 转空，验证「重置→回读→表格清空」渲染链。
"""
import json
import sys

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8023/xianyu/anticrawl"
CHROME = "C:/Users/hspcadmin/AppData/Local/ms-playwright/chromium-1255/chrome-win64/chrome.exe"

STATUS = {"ok": True,
          "stats": {"total": 10, "active": 7, "disabled": 1, "cooled": 2,
                    "available_for_acquire": 5, "avg_latency_ms": 312.4,
                    "fail_threshold": 3},
          "probe": {"available": True, "reason": "ok"}}
COOLDOWNS = {"ok": True, "count": 2,
             "items": [{"proxy_id": 3, "remaining_sec": 42.3},
                       {"proxy_id": 8, "remaining_sec": 9.0}]}
COOLDOWNS_EMPTY = {"ok": True, "count": 0, "items": []}
LIMITS = {"ok": True,
          "rules": {"search.goofish.com": {"qps": 0.5, "jitter_ratio": 0.3,
                                            "max_queue": 64, "description": "搜索域"}},
          "buckets": {"search.goofish.com": {"qps": 0.5, "jitter_ratio": 0.3,
                                              "max_queue": 64, "next_in_sec": 1.25}}}
HEALTH = {"ok": True, "count": 2, "results": [
    {"proxy_id": 1, "healthy": True, "latency_ms": 210},
    {"proxy_id": 2, "healthy": False, "error": "timeout"}]}

# 同页兄弟组件（FR-05 全局暂停 / FR-17 熔断）的契约形状，
# stub catch-all 的 {items:[]} 会让它们渲染时 .map/.length 崩页
RISK_STATUS = {"scopes": [
    {"scope": s, "label": l, "paused": False, "reason": "", "updated_at": None, "updated_by": ""}
    for s, l in (("collect", "采集"), ("evaluate", "评估"), ("execute", "执行"))],
    "paused_scopes": [], "any_paused": False, "summary": "全局运行正常",
    "revision": 1, "generated_at": "2026-11-29T10:00:00"}
CIRCUIT_STATUS = {"status": "ok", "circuit": {
    "overall": "closed", "triggered_count": 0, "affected_scopes": [], "sources": [],
    "ramp": {"in_ramp": False, "remaining_sec": 0, "rate_factor": 1.0},
    "generated_at": "2026-11-29T10:00:00"}}

state = {"cooled": COOLDOWNS}
log = []


def handle_sibling(route):
    url = route.request.url.split("?")[0]
    body = RISK_STATUS if url.endswith("/risk/status") else CIRCUIT_STATUS
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps(body, ensure_ascii=False))


# AntiCrawl 页既有各卡片的空态契约（frontend/src/api/anticrawl.ts 接口形状），
# stub catch-all 的 {items:[]} 缺字段会让卡片 .map 崩掉整个懒加载页
def handle_anticrawl(route):
    url = route.request.url.split("?")[0]
    if url.endswith("/strategy"):
        body = {"ok": True, "recommended": "launch", "reason": "stub",
                "available_strategies": ["launch", "cdp"], "details": {}}
    elif url.endswith("/session/status"):
        body = {"ok": True, "active": False, "strategy": "launch",
                "fingerprint_profile": "base", "token_age_sec": None,
                "token_expired": None, "health_score": None,
                "health_action": "none", "waf_status": "normal",
                "cookie_layers": {}, "freq_stats": {}, "captcha_stats": {},
                "started_at": 0, "uptime_sec": 0}
    elif url.endswith("/fingerprint"):
        body = {"ok": True, "mode": "launch",
                "profile": {"name": "base", "ua": "stub", "platform": "Win32",
                            "vendor": "stub", "hardware_concurrency": 8,
                            "device_memory": 8, "gpu_vendor": "stub",
                            "gpu_renderer": "stub", "screen_width": 1920,
                            "screen_height": 1080, "color_depth": 24,
                            "pixel_ratio": 1, "languages": ["zh-CN"]},
                "stealth_scripts_count": 0}
    elif url.endswith("/freq/stats"):
        body = {"ok": True, "total_requests": 0, "noise_requests": 0, "noise_ratio": 0}
    elif url.endswith("/cookies/layers"):
        body = {"ok": True, "layers": {}}
    elif url.endswith("/health"):
        body = {"ok": True, "score": 100, "cookie_valid": True, "api_reachable": True,
                "page_accessible": True, "waf_status": "normal", "action": "none",
                "details": {}, "is_healthy": True, "needs_attention": False}
    else:
        body = {"ok": True}
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps(body, ensure_ascii=False))


def handle(route):
    req = route.request
    url = req.url.split("?")[0]
    method = req.method
    body = STATUS
    if url.endswith("/cooldowns"):
        body = state["cooled"]
    elif url.endswith("/limits") and method == "GET":
        body = LIMITS
    elif url.endswith("/cooldown/reset"):
        state["cooled"] = COOLDOWNS_EMPTY
        body = {"ok": True, "cleared": 2}
    elif url.endswith("/health"):
        body = HEALTH
    elif url.endswith("/limits"):
        body = {"ok": True, "host": "search.goofish.com", "qps": 2}
    log.append(f"{method} {url.rsplit('/api/v3/', 1)[-1]}")
    route.fulfill(status=200, content_type="application/json",
                  body=json.dumps(body, ensure_ascii=False))


def overflow(page):
    return page.evaluate(
        "() => { const d = document.documentElement;"
        " return { scrollW: d.scrollWidth, innerW: window.innerWidth } }")


def dismiss_tour(pg):
    # 新手引导 Tour 遮罩会拦截点击（T06865 实测同款），审计前直接移除
    pg.evaluate("""() => {
      document.querySelectorAll('[class*="ant-tour"]').forEach((el) => el.remove());
    }""")


failures = []
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=CHROME)
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    ctx.route("**/api/v3/proxy-pool/**", handle)
    ctx.route("**/api/v3/risk/status", handle_sibling)
    ctx.route("**/api/v3/circuit/status", handle_sibling)
    ctx.route("**/api/anticrawl/**", handle_anticrawl)
    page = ctx.new_page()
    page.goto(BASE, wait_until="networkidle")

    if page.query_selector(".ant-result"):
        failures.append("ErrorBoundary (.ant-result) 出现，页面渲染失真")

    panel = page.wait_for_selector("[data-testid='proxy-pool-panel']", timeout=15000)
    if not panel:
        failures.append("proxy-pool-panel 未挂载")
        sys.exit("\n".join(failures))

    text = panel.inner_text()
    for needle in ["可取代理", "代理总数", "42.3s", "下个令牌 1.25s", "健康检查"]:
        if needle not in text:
            failures.append(f"面板缺少内容: {needle}")

    # 桌面最小宽度起的溢出审计（<768px 由 App.tsx Navigate 到 /m/，属规格行为）
    for w in (768, 992, 1280):
        page.set_viewport_size({"width": w, "height": 900})
        page.wait_for_timeout(400)
        ov = overflow(page)
        if ov["scrollW"] > ov["innerW"]:
            failures.append(f"窄屏溢出 @{w}px: scrollWidth={ov['scrollW']} > innerWidth={ov['innerW']}")

    # 375px：验证按规格重定向移动版（桌面面板不在窄屏渲染是预期）
    page.set_viewport_size({"width": 375, "height": 812})
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_timeout(1200)
    if "/xianyu/m/" not in page.url:
        failures.append(f"375px 未按规格重定向移动版，实际 URL: {page.url}")

    # 全部重置 → 二次确认 → 冷却表清空（回读链）
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(BASE, wait_until="networkidle")
    page.wait_for_selector("[data-testid='proxy-pool-panel']", timeout=15000)
    dismiss_tour(page)
    page.get_by_role("button", name="全部重置").click()
    page.wait_for_selector(".ant-modal-confirm", timeout=5000)
    page.locator(".ant-modal-confirm").get_by_role("button", name="确认清空").click()
    page.wait_for_selector("text=当前没有冷却中的代理", timeout=5000)
    probe = page.locator("[data-testid='proxy-pool-panel']")
    if "可取代理" not in probe.inner_text():
        failures.append("重置回读后探测状态丢失")

    # QPS 热更新回读：改值→保存→按钮消失（回读后 dirty 清零）
    page.locator("input[aria-label='search.goofish.com QPS']").fill("2")
    page.get_by_role("button", name="保 存").click()
    page.wait_for_timeout(600)
    if page.get_by_role("button", name="保 存").count() > 0:
        failures.append("保存后仍显示保存按钮（/limits 回读未生效）")
    page.screenshot(path="scripts/a11y/out/proxy_pool_panel_t06867.png", full_page=False)
    browser.close()

print("API 调用序列:", " | ".join(log))
print("RESULT:", "PASS" if not failures else "FAIL")
for f in failures:
    print(" -", f)
sys.exit(0 if not failures else 1)
