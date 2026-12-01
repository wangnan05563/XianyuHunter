# -*- coding: utf-8 -*-
"""T06806 定向复核（run6 全矩阵在 390 档卡死的绕行）：
对关键路由验证本轮修复是否生效——axe(button-name/label/mismatch)、
对比度（新算法）、390 溢出。每页默认超时 25s，单页失败不阻断。
"""
import io
import json
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "a11y"))

from audit_t06806 import AXE_JS, CHROME, CONTRAST_JS, OVERFLOW_JS  # noqa: E402

ROUTES = ["/", "/tasks", "/items", "/price-dashboard", "/config/notifier",
          "/chatbot", "/export", "/m/opportunities", "/m/inbox", "/m/pair"]
BASE = "http://127.0.0.1:8020/xianyu"

from playwright.sync_api import sync_playwright  # noqa: E402

out = {}
with sync_playwright() as p:
    b = p.chromium.launch(headless=True, executable_path=CHROME)
    for w, h in [(1440, 900), (390, 844)]:
        pg = b.new_page(viewport={"width": w, "height": h})
        pg.set_default_timeout(25000)
        for rt in ROUTES:
            key = f"{w}{rt}"
            try:
                pg.goto(BASE + rt, wait_until="load", timeout=20000)
                pg.wait_for_timeout(1800)
                if w == 390:
                    out[key] = {"overflow": pg.evaluate(OVERFLOW_JS)}
                else:
                    if not pg.evaluate("() => !!window.axe"):
                        pg.add_script_tag(path=str(AXE_JS))
                    viol = pg.evaluate("""async () => {
                      const r = await axe.run(document, {resultTypes: ['violations']});
                      return r.violations.filter(v => v.impact === 'critical' || v.impact === 'serious')
                        .map(v => ({id: v.id, impact: v.impact, n: v.nodes.length,
                                    sample: v.nodes.slice(0,2).map(x => x.target)}));
                    }""")
                    out[key] = {"axe": viol, "contrast": pg.evaluate(CONTRAST_JS)}
            except Exception as e:  # noqa: BLE001
                out[key] = {"error": str(e)[:160]}
            print(key, "->", json.dumps(out[key], ensure_ascii=False)[:220], flush=True)
        pg.close()
    b.close()

Path(REPO / "scripts" / "a11y" / "out" / "t06806_recheck.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
print("saved t06806_recheck.json")
