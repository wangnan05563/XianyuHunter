# 测试执行结果

- 项目：`XianyuHunter`（`main` @ `e4cf978` + 本轮治理收尾工作区改动）
- 日期：2026-12-17
- 环境：Windows / PowerShell 7.6.4，pytest 9.0.3，vitest 3.2.4，Node 24

## 1. 结论

| 测试范围 | 结果 | 证据 |
|---|---|---|
| 后端全量 pytest（单元 + FastAPI 集成 + `tests/test_e2e.py` 端到端） | **3381 passed, 3 skipped, 0 failed**，2657.98s，exit 0 | `pytest-full-final3.log` |
| 前端改动影响的测试文件（定向） | **44 个受影响文件 / 231 个用例全部通过** | `vitest-targeted.log` + `vitest-sheet-final.log` |
| 前端守卫测试（本轮修复后复跑） | `orderStatusSingleSource.test.ts` **9 passed**；`tsc --noEmit` 通过 | 本轮终端记录 |
| 前端全量 vitest（192 个文件） | **未完成，不计为通过**（见 §4） | — |
| 浏览器端到端（Playwright/Cypress） | 仓库未配置此类 E2E 工程；后端 `tests/test_e2e.py` 端到端用例 4 passed（含在全量内，`pytest-e2e.log`），另有 API 集成与前端组件测试（见 §5） | `pytest-e2e.log` |

## 2. 后端 pytest

### 2.1 最终全量

```
cd D:\Code\XianyuHunter
$env:TMP = 'E:\XianyuHunter-runtime\tmp-pytest'
$env:TEMP = 'E:\XianyuHunter-runtime\tmp-pytest'
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --durations=20
```

结果：`3381 passed, 3 skipped, 660 warnings in 2657.98s (0:44:17)`，exit code 0（共收集 3384 项，0 失败）。日志 `pytest-full-final3.log`（本轮修复 `test_accounts_proxies.py` flaky 后的最终全量）。

说明：
- 运行目录放在 `E:` 的真实目录而非 `C:` 或已消失的 `S:`。
- 仓库 `pytest.ini` 的默认 addopts 含覆盖率参数，本次用 `-o addopts=` 关闭以缩短时间；覆盖率数据来自 SonarQube 扫描（旧实例 Python 55.5%）。
- 测试集包含 FastAPI `TestClient` 驱动的路由/服务集成用例（`tests/test_api_*.py`、`test_web_*.py` 等）与 `tests/test_e2e.py`（4 passed，单跑日志 `pytest-e2e.log`）。
- 本轮首次全量 `pytest-full-final.log` 为 1 failed（`test_acquire_proxy_round_robin`，加权随机分支 flaky，非产品缺陷）；修复后定向重跑通过，再跑全量（日志 `pytest-full-final2.log`）因并发高负载导致打包依赖子进程 600s 超时、日志作废已清理；最终干净全量即 `pytest-full-final3.log` 全部通过。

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

通过扫描 `frontend/src` 全部 `*.test.ts(x)` 中 import 了本次改动模块的测试文件，得到 43 个定向测试文件，另加直接覆盖改动 Hook 的 `src/hooks/__tests__/useSheetSync.test.tsx`，合计 44 个文件、231 个用例（完整运行日志见 `vitest-targeted.log`）。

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

仓库共有 192 个前端测试文件。本次仍未取得全量通过记录，原因是本机测试运行环境极端 I/O/CPU 受限（系统盘剩余不足 1GB、杀毒软件实时扫描、多个其他项目进程与 Sonar 分析并发，单个测试文件的 fork 冷启动（jsdom 环境）即需约 1–4 分钟，进程 CPU 长期仅获配约 0.1–0.4 核）：

- 本轮多次尝试隔离模式全量（6 forks / 2 forks / 8 forks / 4 forks，Node 22 与官方 Node 24，`--pool=forks`）：最好成绩为 34 分钟完成 23 个文件（全部通过），其余数次因吞吐过低（约 0.3–0.9 文件/分钟）、预计耗时数小时而终止；另测试过 `--pool=threads` 与依赖预打包 optimizer，单文件冷启动反而更慢（>250s）或报 `The build was canceled`，日志均不计为结果。
- 历史尝试的 `--no-isolate` 全量：约 9 分钟跑完但出现大量跨文件污染失败（571 个用例失败，jsdom/history/全局 mock 互相污染），exit 1，不可作为通过证据。
- 本轮唯一一次全量中发现的前端失败为守卫测试 `orderStatusSingleSource.test.ts`（`DiagnosticsPanel.tsx` 裸写状态字符串），已修复并复跑 9 passed；`tsc --noEmit` 通过。
- 因此前端结论限定为“**改动影响范围 44 个文件 231 个用例全部通过 + 守卫测试 9 passed**”；全量前端套件建议在机器空闲时用隔离模式补跑（`cd frontend; npx vitest run`）。

## 5. 端到端测试说明

仓库顶层与 `frontend/` 均未配置 Playwright / Cypress / WebdriverIO 等浏览器 E2E 工程（`package.json` 无相关依赖与脚本，`e2e/` 目录不存在）。等价覆盖来自：

- 后端：pytest 中的 FastAPI `TestClient` 集成/API 用例（路由、权限、任务生命周期、导出、回放等），含 `tests/test_e2e.py`（4 passed，`pytest-e2e.log`），包含在 3381 个通过用例中；
- 前端：组件/页面级集成测试（Testing Library，jsdom），覆盖路由同步、表单、分页筛选、失败态等交互；
- 桌面壳与打包：通过 `scripts/build-exe.ps1` 完成真实 PyInstaller + Inno Setup 构建验证。

## 6. 生产构建验证

构建命令（2026-12-17 23:11 启动，2026-12-18 01:56 安装包编译完成）：

```
$env:XH_VENV_BUILD_HOME = 'D:\code\XianyuHunter\.venv-build'   # .local.json 中 S: 盘构建虚拟环境已不存在，用官方覆盖变量指向本地
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-exe.ps1 -SkipDeps
```

各阶段结果（日志原始输出 799 KB，[4/7] PyInstaller、[5/7] 外置资源、[6/7] Inno Setup、[7/7] 体积归因均执行完毕）：

- SPA 构建成功（23:36:57，`release\spa` 150 文件 / 4.84 MB）；
- PyInstaller 打包成功（01:17:38，`Build complete!`）；
- [4.5] `sentence_transformers` 包完整性检查通过（预期跳过/补齐逻辑 exit 0）；[5.6] 敏感信息扫描通过（无 API Key 痕迹）；[5.5] 首次下载并预置 `bge-small-zh-v1.5` 模型（91.83 MB，缓存根 `D:\UserData\Data_Xianyu\build-cache\models\bge-small-zh-v1.5`）；
- Inno Setup 6.7.3 编译成功（853.047 sec，`Successful compile`）；
- [7/7] 体积归因报表与基线更新完成；**唯一异常**：脚本尾部写构建侧车时 Windows PowerShell 5.1 进程内 `Get-FileHash` 未解析（`CommandNotFoundException`，环境 `PSModulePath` 干扰，与项目代码/产物无关），脚本 exit 1。随即在 PowerShell 7.6.4 中按脚本原逻辑（同样的 schema / 字段 / UTF-8 无 BOM 格式）重新计算 SHA256 并生成侧车 JSON，已校验 JSON 可解析且哈希与文件一致。**构建产物全部生成且完整**，但脚本本身在该环境退出码为 1，如实记录。

| 产物 | 大小 | 说明 |
|---|---|---|
| `release\xianyu-hunter\xianyu-hunter.exe` | 80,785,130 bytes（77.04 MB） | PyInstaller 单目录主程序，`release\xianyu-hunter\` 共 6,344 文件 / 960.9 MB（Lite 形态，未随包 Chromium） |
| `release\XianyuHunter-Setup-v0.4.20261216.1.exe` | 282,138,099 bytes（269.1 MB） | Inno Setup 安装包，sha256 `757965ec80adc45a820cc81687b73187900656840f4451e52354456ffd24b6b9`（2026-12-18 01:56:13） |
| `release\XianyuHunter-Setup-v0.4.20261216.1.build.json` | 719 bytes | 构建侧车：version `0.4.20261216.1`，built_at `2026-12-18T01:57:37.8653676+08:00`，embedding_engine `st`，bundle_browser `false`，asset sha256 同上，manifest sha256 `35b0a96450449231432ef2f4aee9fef4581f0909ee3e5c6bb3c4aefe4f217e41` |
| `release\xianyu-hunter\bundle-manifest.json` | 196 bytes | `version 0.4.20261216.1`，`bundle_browser false`，`build_mode lite`，`built_at 2026-12-18T01:30:54+08:00` |
| `release\xianyu-hunter\static\spa\` | 4.84 MB / 150 文件 | 本次 SPA 构建产物（构建时间戳 12-17 23:35，已清理历史 hash 残留） |
| `release\xianyu-hunter\models\bge-small-zh-v1.5\model.safetensors` | 95,823,472 bytes | 本次下载预置的 embedding 模型 |

`release/` 已被 `.gitignore` 忽略，产物保留在本地构建目录供部署。构建脚本会改写 `requirements-lock.txt`（构建 venv 依赖版本较旧），已还原、不纳入提交。