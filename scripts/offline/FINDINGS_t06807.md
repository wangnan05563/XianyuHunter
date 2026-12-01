# T06807 离线能力与发布回滚验证报告（NFR-13 / NFR-11）

日期：2026-12-01 ｜ 载体：release/spa 本地产物 + scripts/a11y/serve_stub_t06806.py 托管（零副作用）

## NFR-13 离线（断网启动 + 抓包 0 外部请求）

- **静态扫描**：`release/spa` 全部 CSS/HTML 无外部字体/CDN 链接；`release/spa/sw.js` 无外部 URL。
  唯一 jsdelivr 命中在 `TidalForagersCanvas-*.js`，为 npm 包 p5 内部惰性字符串（Web Editor 路径，本项目不触发；源码 `import p5 from 'p5'` 本地打包，前端已懒加载分块）。
- **实测抓包**（scripts/offline/verify_offline_t06807.py）：Playwright 拦截全流量，非 127.0.0.1 一律 abort 并记录。
  6 路由（`/ /login /tasks /items /config/notifier /m/opportunities`）：**外部请求=0**，页面骨架全部渲染（含登录页 p5 canvas 与移动端页），exit 0。证据：scripts/offline/out_t06807_offline.json。
- **Full 包离线资源自足性**：release/xianyu-hunter/bundle-manifest.json（build_mode=full，捆绑 chromium-1223、static/spa、config）+ build.json 记录 sha256 证据链；Full 与 Lite 双 exe 在 release/。
- **缺口**：物理断网下双击 exe 冷启动 + 查看本地数据的人工实测未做（见派生单）。

## NFR-11 可维护性（组合根 / 依赖方向 / 测试 / CI）

- **组合根零破坏**：container.py 无本期新服务侵入；四期新能力按既有缝接入——T06804 Outbox 走 `hub._dispatch` 的 `getattr(self, "_outbox", None)` 钩子（hub.py:206，未注入行为不变）、T06802 视觉相似寄生 task.eval_config 无迁移、T06801 pairing 落 web/services、T06803 纯脚本。
- **依赖单向**：`grep "from xianyu_hunter.api" backend/xianyu_hunter/{services,modules}` 0 命中（无 api 反向依赖）。
- **关键路径测试**：tests/test_pairing_fr33.py、test_outbox_nfr0304.py、test_proposals_fr30.py、test_visual_similarity_fr34.py、test_security_nfr050608.py 在册。
- **CI**：.github/workflows/ci.yml 含 backend（pytest -v）+ frontend（lint / npm run test / build）双 job。

## 发布回滚

- scripts/publish-release.py：已公开 Release 采用「临时名→正式名切换→删备份」原子序，失败路径回滚旧资产（:686-708 `.xh-old-` 备份名切换），绝不出现「正式名缺失+旧包已删」中间态；草稿失败保留（:656）。
- 回滚目标：GitHub Releases 历史资产 + release/ 本地版本目录（当前 v0.4.20261130.1 Full/Lite 双包）。

## 结论

NFR-13/11 各判据通过（本地载体口径）；Full 包物理断网人工实测留派生单，verified:false。
