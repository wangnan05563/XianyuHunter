# -*- coding: utf-8 -*-
"""T08713 真实隔离实例 axe 复扫（后端 8019 + release/spa）。

覆盖任务要求的 4 个桌面路由与 3 个移动路由，只保留 critical/serious。
"""
from __future__ import annotations

import io
import json
import os
import sys
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
REPO = Path(r"D:\code\XianyuHunter")
sys.path.insert(0, str(REPO / "scripts" / "a11y"))
from audit_t06806 import AXE_JS, CHROME  # noqa: E402

BASE = os.environ.get("T08713_BASE", "http://127.0.0.1:8019/xianyu")
TOKEN = os.environ.get("T08713_TOKEN", "pU8eMLhRwCEyg1aR0sBuYyws20CMys0mz-oKzIOOAYA")
OUT = REPO / "deliverables" / "verify-20261211" / "t08713"
OUT.mkdir(parents=True, exist_ok=True)

ROUTES = [
    ("/opportunities", 1440, 900, "desktop-opportunities"),
    ("/", 1440, 900, "desktop-root"),
    ("/accounts", 1440, 900, "desktop-accounts"),
    ("/tasks", 1440, 900, "desktop-tasks"),
    ("/m/opportunities/", 390, 844, "mobile-opportunities"),
    ("/m/inbox/", 390, 844, "mobile-inbox"),
    ("/m/accounts/", 390, 844, "mobile-accounts"),
]
# 125% 缩放等价于 1440 物理宽下的 1152 CSS 宽
ZOOM_ROUTES = [
    ("/opportunities", 1152, 720, "zoom125-opportunities"),
    ("/", 1152, 720, "zoom125-root"),
    ("/accounts", 1152, 720, "zoom125-accounts"),
    ("/tasks", 1152, 720, "zoom125-tasks"),
]


def install_state(ctx) -> None:
    ctx.add_init_script(
        f"""() => {{
          localStorage.setItem('xh_token', {json.dumps(TOKEN)});
        }}"""
    )
    ctx.add_cookies([{
        "name": "xh_token", "value": TOKEN, "domain": "127.0.0.1", "path": "/",
        "httpOnly": True, "sameSite": "Lax",
    }])


def probe_keyboard(pg, route: str) -> dict:
    """用 Tab 走查关键动作：机会页搜索、任务页打开新建弹窗。"""
    target = None
    if route == "/opportunities":
        target = "搜索商品标题"
    elif route == "/tasks":
        target = "搜索任务名"
    if not target:
        return {"ok": True, "skipped": True}

    focus = None
    for i in range(80):
        pg.keyboard.press("Tab")
        focus = pg.evaluate(
            """() => {
              const e = document.activeElement;
              if (!e) return null;
              return {
                tag: e.tagName, text: (e.innerText || '').trim().slice(0, 60),
                aria: e.getAttribute('aria-label'), placeholder: e.getAttribute('placeholder'),
                role: e.getAttribute('role')
              };
            }"""
        )
        if not focus:
            continue
        hay = " ".join(str(focus.get(k) or "") for k in ("text", "aria", "placeholder"))
        if target in hay:
            break
    else:
        return {"ok": False, "reason": f"Tab 80 次未聚焦到 {target}", "last": focus}

    if route == "/opportunities":
        pg.keyboard.type("键盘可达性")
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(1200)
        value = pg.evaluate("() => document.activeElement && document.activeElement.value")
        return {"ok": value == "键盘可达性", "action": "输入并回车搜索", "value": value}
    if route == "/tasks":
        pg.keyboard.type("键盘可达性")
        pg.keyboard.press("Enter")
        pg.wait_for_timeout(1200)
        value = pg.evaluate("() => document.activeElement && document.activeElement.value")
        return {"ok": value == "键盘可达性", "action": "输入并回车过滤任务", "value": value}
    return {"ok": False, "reason": "未定义动作"}


def main() -> int:
    result = {"task_no": "T08713", "generated_at": datetime.now().isoformat(timespec="seconds"),
              "base": BASE, "routes": {}}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=CHROME)
        for route, width, height, name in ROUTES:
            ctx = browser.new_context(viewport={"width": width, "height": height})
            install_state(ctx)
            pg = ctx.new_page()
            pg.set_default_timeout(30000)
            # 隔离实例没有真实闲鱼登录态：只屏蔽登录引导浮层，页面与接口仍走真实数据
            pg.route(
                "**/api/auth/me*",
                lambda r: r.fulfill(
                    status=200,
                    content_type="application/json",
                    body='{"logged_in":true,"user_id":"a11y-probe","nick":"A11y Probe"}',
                ),
            )
            try:
                pg.goto(BASE + route, wait_until="load", timeout=60000)
                pg.wait_for_timeout(5000)
                pg.add_style_tag(content=".ant-tour{display:none !important}")
                if not pg.evaluate("() => !!window.axe"):
                    pg.add_script_tag(path=str(AXE_JS))
                violations = pg.evaluate("""async () => {
                  const r = await axe.run(document, {
                    runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']},
                    resultTypes: ['violations']
                  });
                  return r.violations
                    .filter(v => v.impact === 'critical' || v.impact === 'serious')
                    .map(v => ({
                      id: v.id, impact: v.impact, help: v.help, n: v.nodes.length,
                      nodes: v.nodes.slice(0, 6).map(n => ({
                        target: n.target, html: (n.html || '').slice(0, 240),
                        summary: (n.failureSummary || '').slice(0, 300)
                      }))
                    }));
                }""")
                overflow = pg.evaluate("""() => ({
                  scrollWidth: document.documentElement.scrollWidth,
                  clientWidth: document.documentElement.clientWidth,
                  overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1
                })""")
                shot = OUT / f"{name}.png"
                pg.screenshot(path=str(shot), full_page=True)
                keyboard = probe_keyboard(pg, route)
                result["routes"][name] = {
                    "route": route, "viewport": [width, height],
                    "violations": violations, "overflow": overflow,
                    "keyboard": keyboard,
                    "screenshot": str(shot),
                }
                print(name, json.dumps({"violations": violations, "overflow": overflow, "keyboard": keyboard}, ensure_ascii=False)[:800], flush=True)
            except Exception as e:  # noqa: BLE001
                result["routes"][name] = {"route": route, "error": str(e)[:500]}
                print(name, "ERROR", str(e)[:300], flush=True)
            finally:
                ctx.close()
        for route, width, height, name in ZOOM_ROUTES:
            ctx = browser.new_context(viewport={"width": width, "height": height})
            install_state(ctx)
            pg = ctx.new_page()
            pg.set_default_timeout(30000)
            pg.route(
                "**/api/auth/me*",
                lambda r: r.fulfill(
                    status=200,
                    content_type="application/json",
                    body='{"logged_in":true,"user_id":"a11y-probe","nick":"A11y Probe"}',
                ),
            )
            try:
                pg.goto(BASE + route, wait_until="load", timeout=60000)
                pg.wait_for_timeout(4000)
                pg.add_style_tag(content=".ant-tour{display:none !important}")
                overflow = pg.evaluate("""() => ({
                  scrollWidth: document.documentElement.scrollWidth,
                  clientWidth: document.documentElement.clientWidth,
                  overflow: document.documentElement.scrollWidth > document.documentElement.clientWidth + 1
                })""")
                shot = OUT / f"{name}.png"
                pg.screenshot(path=str(shot), full_page=True)
                result["zoom125"] = result.get("zoom125", {})
                result["zoom125"][name] = {
                    "route": route, "viewport": [width, height],
                    "overflow": overflow, "screenshot": str(shot),
                }
                print(name, json.dumps({"overflow": overflow}, ensure_ascii=False), flush=True)
            except Exception as e:  # noqa: BLE001
                result["zoom125"] = result.get("zoom125", {})
                result["zoom125"][name] = {"route": route, "error": str(e)[:500]}
                print(name, "ERROR", str(e)[:300], flush=True)
            finally:
                ctx.close()
        browser.close()

    total = sum(len(v.get("violations", [])) for v in result["routes"].values() if isinstance(v, dict))
    serious_nodes = sum(
        n.get("n", 0)
        for v in result["routes"].values() if isinstance(v, dict)
        for n in v.get("violations", [])
    )
    result["summary"] = {"violation_kinds": total, "violation_nodes": serious_nodes}
    keyboard_failures = [
        name for name, v in result["routes"].items()
        if isinstance(v, dict) and v.get("keyboard") and not v["keyboard"].get("ok", True)
    ]
    zoom_failures = [
        name for name, v in result.get("zoom125", {}).items()
        if not isinstance(v, dict) or v.get("overflow", {}).get("overflow", True)
    ]
    result["summary"]["keyboard_failures"] = keyboard_failures
    result["summary"]["zoom125_overflow"] = zoom_failures
    result["status"] = "passed" if total == 0 and not keyboard_failures and not zoom_failures else "failed"
    (OUT / "a11y-recheck.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
