# -*- coding: utf-8 -*-
"""Deep-ish UI probe v2: per-route smoke + control inventory.

Expands collapsibles, tabs, dropdown triggers, table selection bar and wizard
steps (no destructive click), captures every visible candidate control/label,
then matches each UI-map function point label against them.
"""
import json
import os
import re
from playwright.sync_api import sync_playwright

TMP = os.environ["TEMP"]
BASE = os.environ.get("XH_BASE", "http://127.0.0.1:8010/xianyu")
ENV_PATH = os.path.join(TMP, "xh_ui_audit", ".env")
SHOT_DIR = os.path.join(TMP, "xh_ui_audit", "shots2")
os.makedirs(SHOT_DIR, exist_ok=True)
CHROME = r"C:\Users\hspcadmin\AppData\Local\ms-playwright\chromium-1255\chrome-win64\chrome.exe"

CAND_JS = r"""
() => {
  const vis = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const out = [];
  const push = (el, text, kind) => {
    text = (text || '').trim().replace(/\s+/g, ' ');
    if (!text) return;
    const r = el.getBoundingClientRect();
    out.push({tag: el.tagName.toLowerCase(), kind: kind, text: text.slice(0, 120),
              x: Math.round(r.x), y: Math.round(r.y)});
  };
  const inter = 'button, a, [role="button"], [role="menuitem"], .ant-tabs-tab, .ant-menu-item, .ant-select-selector, .ant-switch, .ant-checkbox-wrapper, .ant-radio-wrapper, input, textarea, .ant-table-column-title, .ant-dropdown-trigger, .ant-collapse-header, .ant-pagination-item, .ant-btn';
  document.querySelectorAll(inter).forEach((el) => {
    if (!vis(el)) return;
    let text = (el.innerText || el.value || el.getAttribute('placeholder') || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
    if (!text) {
      const fi = el.closest('.ant-form-item');
      if (fi) {
        const lb = fi.querySelector('.ant-form-item-label label');
        if (lb) text = lb.innerText;
      }
    }
    push(el, text, 'interactive');
  });
  document.querySelectorAll('.ant-form-item-label label, .ant-descriptions-item-label, th, .ant-table-column-title, label, .ant-collapse-header-text, .ant-tabs-tab-btn, .ant-menu-title-content, .ant-typography, h1, h2, h3, legend').forEach((el) => {
    if (!vis(el)) return;
    push(el, el.innerText || el.textContent, 'label');
  });
  return out;
}
"""

PAGE_JS = r"""
() => ({
  title: document.title,
  bodyChars: (document.body.innerText || '').length,
  blank: (document.body.innerText || '').trim().length < 20,
  errorBoundary: document.body.innerText.includes('页面出错了') || document.body.innerText.includes('Something went wrong'),
  spin: [...document.querySelectorAll('.ant-spin-spinning')].filter(e => e.offsetParent !== null).length,
  h1h2: [...document.querySelectorAll('h1,h2')].filter(e => e.offsetParent !== null).map(e => (e.textContent || '').trim().slice(0, 40)),
  alert: [...document.querySelectorAll('.ant-alert')].filter(e => e.offsetParent !== null).map(e => (e.innerText || '').trim().slice(0, 80)),
})
"""


def norm(s):
    s = str(s or "").lower()
    s = re.sub(r"[（(].*?[)）]", "", s)
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s)
    return s


def bigrams(s):
    s = norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)} if len(s) > 1 else {s}


def score(label, cand):
    a, b = norm(label), norm(cand)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.92 if min(len(a), len(b)) >= 2 else 0.8
    ga, gb = bigrams(a), bigrams(b)
    if not ga or not gb:
        return 0.0
    j = len(ga & gb) / len(ga | gb)
    cover = len(ga & gb) / len(ga)
    return round(max(j, cover * 0.85), 3)


def read_token():
    for line in open(ENV_PATH, encoding="utf-8"):
        if line.strip().startswith("WEB_TOKEN="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("no WEB_TOKEN")


def collect(page, store):
    try:
        for c in page.evaluate(CAND_JS):
            key = (c["kind"], c["text"])
            if key not in store:
                store[key] = c
    except Exception:
        pass


def try_click(loc, page, wait=350):
    try:
        if loc.count() == 0:
            return False
        el = loc.first
        el.scroll_into_view_if_needed(timeout=1200)
        el.click(timeout=1500)
        page.wait_for_timeout(wait)
        return True
    except Exception:
        return False


def dismiss_overlays(page):
    """关闭首次进入的导览/通知浮层，避免遮挡页面控件盘点。"""
    for txt in ("结束导览", "跳过", "跳过导览", "我知道了", "知道了"):
        try:
            loc = page.locator("button:visible", has_text=re.compile("^" + txt + "$"))
            if loc.count():
                loc.first.click(timeout=1200)
                page.wait_for_timeout(250)
        except Exception:
            pass
    for sel in (".ant-modal-close", ".ant-notification-notice-close", ".ant-popconfirm .ant-btn-default"):
        try:
            loc = page.locator(sel + ":visible")
            for i in range(min(loc.count(), 3)):
                loc.nth(i).click(timeout=800)
                page.wait_for_timeout(150)
        except Exception:
            pass
    try:
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
    except Exception:
        pass


def expand_page(page, store, shot_prefix, step_shots, route):
    # collapsibles
    heads = page.locator('.ant-collapse-header:visible')
    for i in range(min(heads.count(), 10)):
        try_click(heads.nth(i), page, 250)
        collect(page, store)
    # tabs
    tabs = page.locator('.ant-tabs-tab:visible')
    for i in range(min(tabs.count(), 12)):
        try_click(tabs.nth(i), page, 500)
        collect(page, store)
    # dropdown triggers (text based, avoid anchors with href)
    trig_sel = '.ant-dropdown-trigger:visible'
    trigs = page.locator(trig_sel)
    clicked = 0
    for i in range(min(trigs.count(), 12)):
        t = trigs.nth(i)
        try:
            if t.evaluate("e => e.tagName.toLowerCase() === 'a' && e.getAttribute('href')"):
                continue
            txt = (t.inner_text(timeout=500) or '').strip()
            if len(txt) > 12:
                continue
            before = len(store)
            try:
                t.hover(timeout=900)
                page.wait_for_timeout(420)
                collect(page, store)
            except Exception:
                pass
            if len(store) == before:
                t.click(timeout=1200)
                page.wait_for_timeout(320)
                collect(page, store)
            page.keyboard.press("Escape")
            page.wait_for_timeout(120)
            clicked += 1
        except Exception:
            continue
    # row checkbox -> batch bar
    rcb = page.locator('.ant-table-tbody .ant-checkbox-input:visible')
    if rcb.count():
        try:
            rcb.first.click(timeout=1500)
            page.wait_for_timeout(600)
            collect(page, store)
            rcb.first.click(timeout=1500)
            page.wait_for_timeout(200)
        except Exception:
            pass
    # table select-all -> batch bar
    cb = page.locator('.ant-table-thead .ant-checkbox-input:visible')
    if cb.count():
        try:
            cb.first.click(timeout=1500)
            page.wait_for_timeout(500)
            collect(page, store)
            cb.first.click(timeout=1500)
            page.wait_for_timeout(200)
        except Exception:
            pass
    # dirty-state pass: 配置类页面改动输入可暴露「恢复默认/放弃修改」类动作（不保存）
    if route.startswith("/config") or route in ("/items", "/evaluations"):
        nums = page.locator(".ant-input-number-input:visible, input[type=text]:visible")
        for i in range(min(nums.count(), 3)):
            try:
                el = nums.nth(i)
                if el.input_value(timeout=500):
                    continue
                el.click(timeout=800)
                el.fill("120", timeout=800)
                page.keyboard.press("Tab")
                page.wait_for_timeout(250)
                collect(page, store)
            except Exception:
                continue
    # radio/segmented switches (login method tabs etc.)
    for sel in (".ant-radio-button-wrapper:visible", ".ant-segmented-item:visible"):
        loc = page.locator(sel)
        for i in range(min(loc.count(), 6)):
            try_click(loc.nth(i), page, 350)
            collect(page, store)
    # wizard steps
    for s in range(7):
        if s == 0:
            # 常见必填项：任务名称 / 关键词，填测试值仅为推进步骤，不保存
            for lab, val in (("任务名称", "UI审计任务"), ("商品关键词", "iPhone"), ("关键词", "iPhone")):
                try:
                    inp = page.locator(".ant-form-item:visible", has_text=lab).locator("input:visible").first
                    if inp.count() and not inp.input_value(timeout=500):
                        inp.fill(val, timeout=800)
                        page.wait_for_timeout(150)
                except Exception:
                    pass
            collect(page, store)
        nxt = page.locator("button:visible", has_text=re.compile(r"^(下一步|继续|Continue|Next|跳过|跳过此步|Skip)$"))
        if nxt.count() == 0:
            break
        btn = nxt.first
        try:
            if not btn.is_enabled():
                break
            btn.click(timeout=2000)
            page.wait_for_timeout(700)
            collect(page, store)
            if len(step_shots) < 3:
                p = os.path.join(SHOT_DIR, f"{shot_prefix}_step{s+1}.png")
                page.screenshot(path=p, full_page=True)
                step_shots.append(p)
        except Exception:
            break


def main():
    nodes = json.load(open(os.path.join(TMP, "ui_nodes.json"), encoding="utf-8"))
    by_route = {}
    for no, data in nodes.items():
        n = (data or {}).get("node") or {}
        by_route.setdefault(n.get("route") or "/", []).append({"taskNo": no, "node": n})

    token = read_token()
    results = {"base": BASE, "routes": {}, "nodes": {}}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=CHROME, args=["--disable-dev-shm-usage"])
        ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
        ctx.add_cookies([{"name": "xh_token", "value": token, "domain": "127.0.0.1", "path": "/"}])
        page = ctx.new_page()
        console_errors, page_errors, failed_reqs = [], [], []
        page.on("console", lambda m: console_errors.append(m.text[:200]) if m.type == "error" else None)
        page.on("pageerror", lambda e: page_errors.append(str(e)[:200]))
        page.on("response", lambda r: failed_reqs.append(f"{r.status} {r.url[-90:]}") if r.status >= 400 else None)

        for idx, route in enumerate(sorted(by_route)):
            url = BASE + ("/" if route == "/" else route)
            console_errors.clear(); page_errors.clear(); failed_reqs.clear()
            info = {"route": route, "url": url, "nodes": []}
            prefix = re.sub(r"[^a-z0-9]+", "_", route.strip("/") or "root")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(1500)
                for _ in range(8):
                    if page.evaluate("() => [...document.querySelectorAll('.ant-spin-spinning')].filter(e=>e.offsetParent!==null).length") == 0:
                        break
                    page.wait_for_timeout(700)
                page.wait_for_timeout(600)
                dismiss_overlays(page)
                page.wait_for_timeout(400)
                info["metrics"] = page.evaluate(PAGE_JS)
                info["landed"] = page.evaluate("() => location.pathname")
                base_shot = os.path.join(SHOT_DIR, prefix + ".png")
                page.screenshot(path=base_shot, full_page=True)
                info["screenshot"] = base_shot
                store = {}
                collect(page, store)
                step_shots = []
                expand_page(page, store, prefix, step_shots, route)
                info["stepScreenshots"] = step_shots
                cands = list(store.values())
                info["candidateCount"] = len(cands)
                info["candidates"] = [{"text": c["text"], "kind": c["kind"]} for c in cands[:500]]
                for item in by_route[route]:
                    n = item["node"]
                    label = (n.get("path") or [""])[-1]
                    best, best_s = None, 0.0
                    for c in cands:
                        s = score(label, c["text"])
                        if s > best_s:
                            best, best_s = c, s
                    info["nodes"].append({
                        "taskNo": item["taskNo"], "label": label, "code": n.get("code"),
                        "match": best, "score": best_s,
                        "found": best_s >= 0.55,
                    })
            except Exception as e:
                info["error"] = str(e)[:300]
            info["consoleErrors"] = console_errors[:6]
            info["pageErrors"] = page_errors[:6]
            info["http4xx5xx"] = failed_reqs[:10]
            results["routes"][route] = info
            for item in info.get("nodes", []):
                results["nodes"][item["taskNo"]] = {"route": route, **item}
            found = sum(1 for x in info.get("nodes", []) if x["found"])
            print(f"[{idx+1}/{len(by_route)}] {route} nodes={len(info.get('nodes', []))} found={found} "
                  f"cand={info.get('candidateCount')} blank={info.get('metrics', {}).get('blank')} err={info.get('error', '')[:60]}", flush=True)
        browser.close()

    json.dump(results, open(os.path.join(TMP, "probe_result2.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    total = len(results["nodes"]); found = sum(1 for v in results["nodes"].values() if v["found"])
    print("TOTAL", total, "FOUND", found, "RATE", round(found / max(total, 1), 3))


if __name__ == "__main__":
    main()
