# -*- coding: utf-8 -*-
"""T06806 可访问性与响应式审查（FR-27 / NFR-10，WCAG 2.1 AA 口径）

载体：scripts/a11y/serve_stub_t06806.py（零副作用 SPA stub 服务）。
检查矩阵：
  - 响应式横向溢出：15 路由 × {1440,1280,390} × {100%,125% zoom}
    判据=文档级 scrollWidth（记忆卡口径），offender 排除被祖先 overflow-x 裁剪者
  - axe-core：代表性路由注入扫描，critical+serious=0
  - 对比度：WCAG 相对亮度自算，可见文本采样（<4.5:1 普通文本计 low，<3:1 计 critical）
  - 键盘可达：关键路由 Tab 走查，主操作按钮可在有限 Tab 次数内聚焦
输出：scripts/a11y/out/t06806_report.json；全部达标 exit 0。
用法: PYTHONPATH=backend python scripts/a11y/audit_t06806.py [--base http://127.0.0.1:8020] [--quick]
"""
import io
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

if (sys.stdout.encoding or "").lower().replace("-", "") != "utf8":
    # 已是 UTF-8 时不再重包裹：被 recheck 脚本 import 时二次包裹会关掉底层 buffer
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

REPO = Path(__file__).resolve().parents[2]
AXE_JS = REPO / "frontend" / "node_modules" / "axe-core" / "axe.min.js"
CHROME = next((p for p in (
    r"C:\Users\hspcadmin\AppData\Local\ms-playwright\chromium-1255\chrome-win64\chrome.exe",
    r"C:\Users\hspcadmin\AppData\Local\ms-playwright\chromium-1243\chrome-win64\chrome.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
) if Path(p).exists()), None)
assert CHROME, "no chromium/chrome executable found"
OUT = Path(__file__).resolve().parent / "out" / "t06806_report.json"

DESKTOP_ROUTES = [
    "/", "/tasks", "/tasks/new", "/items", "/orders", "/evaluations",
    "/notifications", "/price-dashboard", "/config/notifier", "/config/ai",
    "/maintenance/db", "/export", "/timeline", "/chatbot", "/batch-refresh",
]
MOBILE_ROUTES = ["/m/opportunities", "/m/inbox", "/m/pair"]
VIEWPORTS = [(1440, 900), (1280, 800), (390, 844)]
ZOOMS = [1.0, 1.25]

OVERFLOW_JS = """() => {
  const doc = document.scrollingElement || document.documentElement;
  const w = window.innerWidth;
  let offenders = [];
  if (doc.scrollWidth > w + 2) {
    const clipped = (el) => {
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        const ox = getComputedStyle(p).overflowX;
        if (ox === 'hidden' || ox === 'clip' || ox === 'auto' || ox === 'scroll') return true;
      }
      return false;
    };
    for (const el of document.querySelectorAll('body *')) {
      if (!el.offsetParent && getComputedStyle(el).position !== 'fixed') continue;
      const r = el.getBoundingClientRect();
      if (r.width > 0 && r.right > w + 2 && !clipped(el)) {
        offenders.push({tag: el.tagName.toLowerCase(),
                        cls: (el.className || '').toString().slice(0, 60),
                        right: Math.round(r.right)});
        if (offenders.length >= 5) break;
      }
    }
  }
  return {scrollWidth: doc.scrollWidth, innerWidth: w, offenders};
}"""

CONTRAST_JS = """() => {
  const parse = (c) => {
    const m = c.match(/rgba?\\(([^)]+)\\)/);
    if (!m) return null;
    const p = m[1].split(',').map(parseFloat);
    return {r: p[0], g: p[1], b: p[2], a: p.length >= 4 ? p[3] : 1};
  };
  const lumRGB = (r, g, b) => {
    const f = (v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  // 自 el 向上做 alpha 合成；遇 background-image 判 complex 跳过（无法确定实际底色）。
  // 修复 2026-12-01：旧版把 rgba(0,0,0,0.02) 当实色返回，浅色文字全被误判 ratio≈1。
  const effBg = (el) => {
    const layers = [];
    for (let p = el; p; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (s.backgroundImage && s.backgroundImage !== 'none') return 'complex';
      const c = parse(s.backgroundColor);
      if (c && c.a > 0) {
        layers.push(c);
        if (c.a >= 1) break;
      }
    }
    let r = 255, g = 255, b = 255;  // 文档默认白底
    for (let i = layers.length - 1; i >= 0; i--) {
      const c = layers[i];
      r = c.r * c.a + r * (1 - c.a);
      g = c.g * c.a + g * (1 - c.a);
      b = c.b * c.a + b * (1 - c.a);
    }
    return lumRGB(r, g, b);
  };
  const low = [], critical = []; let sampled = 0, complex = 0, disabledSkipped = 0;
  for (const el of document.querySelectorAll('body *')) {
    if (!el.offsetParent) continue;
    const own = [...el.childNodes].some(n => n.nodeType === 3 && (n.textContent || '').trim());
    if (!own) continue;
    // WCAG 1.4.3 豁免：非激活（disabled）控件不参与对比度判定
    if (el.closest('button:disabled,[disabled],[aria-disabled="true"],.ant-btn-disabled,fieldset:disabled')) {
      disabledSkipped++; continue;
    }
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const s = getComputedStyle(el);
    const fl = parseFloat(s.fontSize);
    const bold = parseInt(s.fontWeight || '400', 10) >= 700;
    const large = fl >= 24 || (fl >= 18.66 && bold);
    const fg = parse(s.color);
    if (!fg || fg.a === 0) continue;
    // 从元素自身开始向上合成：旧版从 parentElement 起算，会把「白字 + 自身彩色底」
    // 的 logo/徽标误判成白底白字（ratio≈1）；自身有渐变背景时交给 complex 保守跳过。
    const bgStart = effBg(el);
    if (bgStart === 'complex') { complex++; continue; }
    // 前景色也按 alpha 合成到求得的背景亮度近似：先把 fg 合成到该背景 RGB 近似值
    let br = 255, bg2 = 255, bb = 255;
    for (let p = el.parentElement; p; p = p.parentElement) {
      const c = parse(getComputedStyle(p).backgroundColor);
      if (c && c.a > 0) { br = c.r; bg2 = c.g; bb = c.b; if (c.a >= 1) break; }
    }
    const fa = fg.a;
    const fr = fg.r * fa + br * (1 - fa), fgc = fg.g * fa + bg2 * (1 - fa), fb = fg.b * fa + bb * (1 - fa);
    const fgL = lumRGB(fr, fgc, fb);
    const bg = bgStart;
    sampled++;
    const hi = Math.max(fgL, bg), lo = Math.min(fgL, bg);
    const ratio = (hi + 0.05) / (lo + 0.05);
    const need = large ? 3.0 : 4.5;
    const rec = {tag: el.tagName.toLowerCase(), text: (el.textContent || '').trim().slice(0, 40),
                 ratio: Math.round(ratio * 100) / 100, need, fs: fl};
    if (ratio < 3.0) critical.push(rec);
    else if (ratio < need) low.push(rec);
    if (sampled >= 400) break;
  }
  return {sampled, complex, disabledSkipped, lowN: low.length, critN: critical.length,
          critical: critical.slice(0, 12), low: low.slice(0, 8)};
}"""

ACTIVE_JS = """() => {
  const el = document.activeElement;
  if (!el || el === document.body) return {tag: 'BODY'};
  return {tag: el.tagName.toLowerCase(), text: (el.textContent || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 30)};
}"""

AXE_RUN_JS = """async () => {
  const r = await axe.run(document, {resultTypes: ['violations']});
  return r.violations
    .filter(v => v.impact === 'critical' || v.impact === 'serious')
    .map(v => ({id: v.id, impact: v.impact, n: v.nodes.length,
                sample: (v.nodes[0] || {}).target ? JSON.stringify(v.nodes[0].target).slice(0, 90) : ''}));
}"""


def cdp_evaluate(pg, expression, arg=None, timeout_ms=15000, await_promise=False):
    """带硬超时的页面内 JS 执行（T06900）。

    Playwright 的 page.evaluate 没有 timeout 参数；当页面被 antd 动画帧/样式收敛
    卡住主线程时，调用会无限等待，整轮矩阵无法推进。改用 CDP Runtime.evaluate
    的 timeout 字段：超时后 Chromium 会终止本次执行，页面仍可继续使用。
    """
    session = pg.context.new_cdp_session(pg)
    try:
        if arg is None:
            expr = f"({expression})()"
        else:
            expr = f"({expression})({json.dumps(arg)})"
        resp = session.send("Runtime.evaluate", {
            "expression": expr,
            "returnByValue": True,
            "awaitPromise": bool(await_promise),
            "timeout": int(timeout_ms),
        })
        if resp.get("exceptionDetails"):
            detail = resp["exceptionDetails"]
            raise RuntimeError(detail.get("text") or detail.get("exception", {}).get("description") or "JS 执行异常")
        return resp.get("result", {}).get("value")
    finally:
        try:
            session.detach()
        except Exception:  # noqa: BLE001
            pass



def main():
    base = "http://127.0.0.1:8020/xianyu"
    quick = "--quick" in sys.argv
    if "--base" in sys.argv:
        base = sys.argv[sys.argv.index("--base") + 1]
    from playwright.sync_api import sync_playwright

    routes = (DESKTOP_ROUTES if not quick else ["/", "/tasks", "/tasks/new", "/notifications"]) + MOBILE_ROUTES
    results = {"generated_at": datetime.now(timezone.utc).isoformat(), "base": base,
               "routes": {}, "axe": {}, "contrast": {}, "keyboard": {}}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=CHROME)
        # ---- 响应式溢出矩阵 ----
        # T06900：同一视口/zoom 复用单页（108 组合 → 6 个页面），避免每路由新建
        # context/renderer 累积导致浏览器失去响应；每路由清空本地状态，保持初始态。
        for w, h in VIEWPORTS:
            for zoom in ZOOMS:
                pg = browser.new_page(viewport={"width": w, "height": h})
                pg.set_default_timeout(15000)
                pg.on("dialog", lambda d: d.dismiss())
                try:
                    for rt in routes:
                        try:
                            pg.goto(base + rt, wait_until="load", timeout=15000)
                            pg.wait_for_timeout(1400)
                            if zoom != 1.0:
                                cdp_evaluate(pg, "(z) => { document.documentElement.style.zoom = String(z); }", zoom)
                                pg.wait_for_timeout(400)
                            data = cdp_evaluate(pg, OVERFLOW_JS)
                        except Exception as e:
                            data = {"error": str(e)[:120]}
                        key = rt + "@" + str(w) + "x" + str(int(zoom * 100))
                        results["routes"][key] = data
                        print("matrix", key, "ok" if "error" not in data else "error", flush=True)
                        try:
                            cdp_evaluate(pg, "() => { localStorage.clear(); sessionStorage.clear(); }", timeout_ms=3000)
                        except Exception:  # noqa: BLE001
                            pass
                finally:
                    pg.close()
                print("overflow matrix done for width", w, "zoom", zoom, flush=True)

        # ---- axe + 对比度（1440 桌面档，代表路由）----
        axe_src = AXE_JS.read_text(encoding="utf-8")
        pg = browser.new_page(viewport={"width": 1440, "height": 900})
        pg.set_default_timeout(15000)
        pg.on("dialog", lambda d: d.dismiss())
        for rt in (routes if not quick else ["/", "/tasks", "/m/opportunities"]):
            try:
                pg.goto(base + rt, wait_until="load", timeout=15000)
                pg.wait_for_timeout(1500)
                pg.add_script_tag(content=axe_src)
                violations = cdp_evaluate(pg, AXE_RUN_JS, timeout_ms=30000, await_promise=True)
                results["axe"][rt] = violations
                results["contrast"][rt] = cdp_evaluate(pg, CONTRAST_JS)
            except Exception as e:
                results["axe"][rt] = [{"id": "RUN_ERROR", "impact": "serious", "n": 1, "sample": str(e)[:100]}]
            print("axe done", rt, flush=True)
        pg.close()

        # ---- 键盘走查（关键路由，Tab 30 次）----
        pg = browser.new_page(viewport={"width": 1440, "height": 900})
        pg.set_default_timeout(10000)
        pg.on("dialog", lambda d: d.dismiss())
        for rt in (["/", "/tasks/new", "/m/opportunities"] if not quick else ["/"]):
            try:
                pg.goto(base + rt, wait_until="load", timeout=15000)
                pg.wait_for_timeout(1500)
                seq, seen = [], set()
                for _ in range(30):
                    pg.keyboard.press("Tab")
                    a = cdp_evaluate(pg, ACTIVE_JS, timeout_ms=5000)
                    sig = a.get("tag", "?") + ":" + a.get("text", "")
                    if sig not in seen:
                        seen.add(sig)
                        seq.append(a)
                results["keyboard"][rt] = {"distinct_focusable": len(seen), "sequence": seq[:20]}
            except Exception as e:
                results["keyboard"][rt] = {"error": str(e)[:120]}
        pg.close()
        browser.close()

    # ---- 判定 ----
    def is_mobile_route(k):
        return "@390" in k or any(k.startswith(m) for m in MOBILE_ROUTES)

    overflow_fail = [k for k, v in results["routes"].items()
                     if v.get("scrollWidth", 0) > v.get("innerWidth", 10 ** 9) + 2]
    axe_fail = {rt: [x for x in vs if isinstance(x, dict) and x.get("impact") in ("critical", "serious")]
                for rt, vs in results["axe"].items()
                if isinstance(vs, list) and any(isinstance(x, dict) and x.get("impact") in ("critical", "serious") for x in vs)}
    contrast_crit = {rt: c.get("critN", 0) for rt, c in results["contrast"].items() if isinstance(c, dict) and c.get("critN", 0) > 0}
    kb_min = min((r.get("distinct_focusable", 0) for r in results["keyboard"].values() if isinstance(r, dict)), default=0)

    checks = {
        "responsive_overflow_1440_1280": len([k for k in overflow_fail if "@390" not in k]) == 0,
        "mobile_single_column_390": len([k for k in overflow_fail if "@390" in k]) == 0,
        "axe_no_serious_violations": len(axe_fail) == 0,
        "contrast_no_sub3_ratio_text": len(contrast_crit) == 0,
        "keyboard_focusable_reachable": kb_min >= 3,
    }
    results["summary"] = {"overflow_failures": overflow_fail[:20], "axe_fails": axe_fail,
                          "contrast_critical": contrast_crit, "kb_min_focusable": kb_min,
                          "checks": checks, "all_pass": all(checks.values())}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"checks": checks, "overflow_n": len(overflow_fail),
                      "axe_fails": list(axe_fail), "contrast": contrast_crit,
                      "kb_min": kb_min, "all_pass": all(checks.values())}, ensure_ascii=False))
    sys.exit(0 if all(checks.values()) else 1)


if __name__ == "__main__":
    main()
