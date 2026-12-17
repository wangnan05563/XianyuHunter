# 测试执行结果

- 项目：`XianyuHunter`（`main` @ `185f491` + 本次治理改动）
- 日期：2026-12-17
- 环境：Windows / PowerShell 7.6.4，pytest 9.0.3，vitest 3.2.4，Node 24

## 1. 结论

| 测试范围 | 结果 | 证据 |
|---|---|---|
| 后端全量 pytest（单元 + FastAPI 集成） | **3384 passed, 660 warnings**，866.60s，exit 0 | `pytest-final.log` |
| 前端改动影响的测试文件（定向） | **44 个受影响文件 / 231 个用例全部通过** | `vitest-targeted.log` + `vitest-sheet-final.log` |
| 前端全量 vitest（192 个文件） | **未完成，不计为通过**（见 §4） | — |
| 浏览器端到端（Playwright/Cypress） | 仓库未配置此类 E2E 工程；相关流程由后端 API 集成测试与前端组件测试覆盖（见 §5） | — |

## 2. 后端 pytest

### 2.1 最终全量

```
cd D:\Code\XianyuHunter
$env:TMP = 'E:\XianyuHunter-runtime\tmp-pytest'
$env:TEMP = 'E:\XianyuHunter-runtime\tmp-pytest'
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --durations=20
```

结果：`3384 passed, 660 warnings in 866.60s (0:14:26)`，exit code 0。日志 `pytest-final.log`（原 `C:\Users\hspcadmin\xh_pytest_final5.log`）。

说明：
- 运行目录放在 `E:` 的真实目录而非 `C:`（当时 C 盘仅剩约 0.1 GB）或 `S:`（运行中该盘消失）。
- 仓库 `pytest.ini` 的默认 addopts 含覆盖率参数，本次用 `-o addopts=` 关闭以缩短时间；覆盖率数据来自 SonarQube 最终扫描（Python 55.5%）。
- 测试集包含 FastAPI `TestClient` 驱动的路由/服务集成用例（`tests/test_api_*.py`、`test_web_*.py` 等）。

### 2.2 全量过程中发现并修复的 flaky / 超时用例

| 用例 | 问题 | 修复 |
|---|---|---|
| `tests/test_packaging_dependencies.py::test_excluded_modules_are_not_needed_at_runtime` | 子进程冷启动导入校验在 300s 超时 | `subprocess.run(timeout=300→600)`，`@pytest.mark.timeout(600→900)` |
| `tests/test_proxy_pool.py::test_acquire_round_robin_by_last_used_at` | 加权随机分支导致轮询断言偶发失败 | `monkeypatch.setattr("xianyu_hunter.modules.proxy_pool.random.random", lambda: 0.0)` 固定分支 |
| `tests/test_proxy_pool.py::test_acquire_concurrent_no_duplicate` | 仅剩 1 个未使用代理时 40% 分支有约 1% 概率抽中已用代理 | 同上固定随机数 |
| `tests/test_mtop_signer.py::test_timestamp_offset_applied` | 两次 `time.time()` 跨毫秒导致偏移差 1ms | `monkeypatch.setattr("xianyu_hunter.modules.mtop_signer.time.time", lambda: 1700000000.0)` |

修复后两次定向重跑及最终全量均通过。第二次全量的 2 个 flaky 失败原始日志保留在 `pytest-run2-flaky.log`。

## 3. 前端 vitest

### 3.1 受影响范围

通过扫描 `frontend/src` 全部 `*.test.ts(x)` 中 import 了本次改动模块的测试文件，得到 43 个定向测试文件（清单见 `C:\Users\hspcadmin\xh_vitest_targeted_files.txt`，原运行日志 `C:\Users\hspcadmin\xh_vitest_targeted.log`），另加直接覆盖改动 Hook 的 `src/hooks/__tests__/useSheetSync.test.tsx`，合计 44 个文件、231 个用例。

执行参数：`vitest run --pool=forks --poolOptions.forks.maxForks=3 --poolOptions.forks.minForks=1`（隔离模式，避免跨文件污染）。

### 3.2 结果

- 首次定向运行：43 个文件中 42 个通过（209 个用例），`SheetWorkspace.test.tsx` 19 个用例中 3 个失败，exit 1。
- 根因：Sonar 无障碍修复把 `SheetTabs.tsx` 的标签点击从外层 `div` 移到内层 `<button className="sheet-tab-hit">`，测试仍点击外层元素；排查时同时暴露 `useSheetSync.ts` 的“栈→URL 先行更新导致旧 location 反向同步”竞态（详情见 `sonar-fix-summary.md` §3.4）。
- 修复 `useSheetSync.ts`、`SheetTabs.tsx` 相关测试选择器后：
  - `SheetWorkspace.test.tsx`：**19 passed / 19**；
  - `useSheetSync.test.tsx`：**3 passed / 3**；
  - 两者合并最终复跑日志 `vitest-sheet-final.log`，exit 0。
- 合并结论：44 个受影响文件、231 个用例全部通过。

### 3.3 定向运行中已通过的模块

覆盖本次所有改动到的前端生产模块：设计系统组件（Button/Chart/EmptyState/Status）、布局（GlobalPauseBanner/GlobalPauseBadge/UserMenu 系列）、页面（Dashboard/BriefingCard/EventStreamSection、Tasks/TaskEditor/TaskVisualConfig/TaskExecutionStepper/TaskBatchEditModal、Opportunities 系列、Proposals、Inbox、Items/ItemList、Accounts、AntiCrawl/ProxyPoolPanel、Evaluations、ReplayDrawer、CopilotDrawer、PriceTrendChart、PriceBenchmarkCard、CircuitStatusBadge、GlobalPauseContext、locales、mobile 页面等）以及 SheetWorkspace 相关测试。

## 4. 前端全量 vitest 的限制（如实披露）

仓库共有约 192 个前端测试文件。本次未取得全量通过记录：

- **隔离模式全量**：主机同时运行多个高负载进程（CPU 长期 91%–99%），每文件耗时 2–8 分钟，多次运行（4 forks / 5 forks）在 20–60 分钟内仅完成约 8–10 个文件且无汇总输出，只能终止，日志不计为结果。
- **`--no-isolate` 全量**：约 9 分钟跑完但出现大量跨文件污染失败（571 个用例失败，jsdom/history/全局 mock 互相污染，末尾还出现 tinypool worker 终止），exit 1，不可作为通过证据。
- 因此前端结论限定为“**改动影响范围 44 个文件 231 个用例全部通过**”；全量前端套件建议在机器空闲时用隔离模式补跑。

## 5. 端到端测试说明

仓库顶层与 `frontend/` 均未配置 Playwright / Cypress / WebdriverIO 等浏览器 E2E 工程（`package.json` 无相关依赖与脚本，`e2e/` 目录不存在）。等价覆盖来自：

- 后端：pytest 中的 FastAPI `TestClient` 集成/API 用例（路由、权限、任务生命周期、导出、回放等），包含在 3384 个通过用例中；
- 前端：组件/页面级集成测试（Testing Library，jsdom），覆盖路由同步、表单、分页筛选、失败态等交互；
- 桌面壳与打包：通过 `scripts/build-exe.ps1` 完成真实 PyInstaller + Inno Setup 构建验证。

## 6. 生产构建验证

构建命令：`powershell -File scripts\build-exe.ps1`（复用已构建的 `release\spa` 与运行依赖，exit 0，日志 `C:\Users\hspcadmin\xh_build2.log`）。

| 产物 | 大小 | 说明 |
|---|---|---|
| `release\xianyu-hunter\xianyu-hunter.exe` | 88,680,193 bytes | PyInstaller 单目录主程序，产物目录共 1,005.9 MB |
| `release\XianyuHunter-Setup-v0.4.20261216.1.exe` | 297,850,873 bytes（284.1 MB） | Inno Setup 安装包，sha256 `1d03e11f01d597d23ae8642e838908579f69c5ebd409b6f2477d648453a142df` |
| `release\XianyuHunter-Setup-v0.4.20261216.1.build.json` | — | 构建元数据：version `0.4.20261216.1`，built_at `2026-12-17T15:07:11+08:00`，embedding_engine `st`，bundle_browser `false`，manifest sha256 `6f0434879e6e64f9c474523588f53f1776147765fd801bf1b076869d6fb053ab` |
| `release\spa\` | 4.84 MB / 150 文件 | 前端静态资源 |

`release/` 已被 `.gitignore` 忽略，产物保留在本地构建目录供部署。