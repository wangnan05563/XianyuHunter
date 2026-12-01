# -*- coding: utf-8 -*-
"""T06807 NFR-13 断网抓包验证：本地托管下 0 外部请求 + 页面可用。

方法：Playwright route 拦截全部请求，非 127.0.0.1:8020 一律 abort 并计数；
覆盖路由含 /login（TidalForagers p5 canvas）与业务页，验证断网时页面骨架
正常渲染（无外部域名请求、无白屏）。
用法: python scripts/offline/verify_offline_t06807.py
"""
import io
import json
import sys
from pathlib import Path

if (sys.stdout.encoding or "").lower().replace("-", "") != "utf8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:8020/xianyu"
CHROME = next((p for p in (
    r"C:\Users\hspcadmin\AppData\Local\ms-playwright\chromium-1255\chrome-win64\chrome.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
) if Path(p).exists()), None)
assert CHROME, "no chromium found"

ROUTES = ["/", "/login", "/tasks", "/items", "/config/notifier", "/m/opportunities"]
out = {"routes": {}, "external_requests": [], "console_errors": {}}

from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path=CHROME)
    for rt in ROUTES:
        ctx = browser.new_context(viewport={"width": 1440, "height": 900})
        ext = []

        def guard(route, _ext=ext):
            url = route.request.url
            try:
                if not url.startswith("http://127.0.0.1:8020"):
                    _ext.append(url[:120])
                    route.abort()
                else:
                    route.continue_()
            except Exception:
                pass

        ctx.route("**/*", guard)
        pg = ctx.new_page()
        errs = []
        pg.on("console", lambda m, _e=errs: _e.append(m.text[:100]) if m.type == "error" else None)
        try:
            pg.goto(BASE + rt, wait_until="load", timeout=20000)
            pg.wait_for_timeout(2500)
            # 业务骨架判据：出现导航/主内容/表单任一即视为渲染成功，非 ErrorBoundary 兜底页
            probe = pg.evaluate("""() => ({
              hasAntLayout: !!document.querySelector('.ant-layout,.ant-pro-layout,form,.ant-table,.ant-card,[class^="m-"],[class*=" m-"]'),
              hasErrorBoundary: !!document.querySelector('[data-testid="error-boundary"], .xh-error-boundary') ||
                /出错|Something went wrong/.test(document.body.innerText.slice(0,200)),
              textLen: document.body.innerText.trim().length,
            })""")
        except Exception as e:
            probe = {"error": str(e)[:150]}
        out["routes"][rt] = probe
        out["external_requests"].extend([rt + " -> " + u for u in ext])
        out["console_errors"][rt] = [e for e in errs if not e.startswith("Failed to load resource")][:5]
        ctx.close()
    browser.close()

n_ext = len(out["external_requests"])
render_fail = [k for k, v in out["routes"].items() if not v.get("hasAntLayout") or v.get("hasErrorBoundary")]
result = {"external_request_count": n_ext, "external": out["external_requests"][:10],
          "render_fail_routes": render_fail,
          "pass": n_ext == 0 and not render_fail}
print(json.dumps(result, ensure_ascii=False, indent=1))
Path("scripts/offline/out_t06807_offline.json").write_text(
    json.dumps({**out, "verdict": result}, ensure_ascii=False, indent=1), encoding="utf-8")
sys.exit(0 if result["pass"] else 1)
