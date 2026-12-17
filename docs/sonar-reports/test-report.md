# 测试执行结果

- 项目：`XianyuHunter`（`main` @ `13dbdf0` + 本轮治理工作区改动）
- 日期：2026-12-17 深夜 – 2026-12-18 上午（Asia/Shanghai）
- 环境：Windows / PowerShell 7.6.4，Python 3.12（pytest 9.0.3），Node 24.14.0，vitest 3.2.4，8 逻辑核 / 64 GB
- 结论：**后端全量与前端全量测试均全部通过，生产安装包已重新构建生成。**

## 1. 总览

| 测试范围 | 结果 | 证据 |
|---|---|---|
| 后端全量 pytest（单元 + FastAPI 集成 + `tests/test_e2e.py` 端到端） | **3381 passed, 3 skipped, 0 failed**，1551.28s，exit 0 | `pytest-governance-final.log` |
| 前端全量 vitest（192 个测试文件） | **192 files passed / 1485 tests passed, 0 failed**，4374.98s | `vitest-full-final.log` |
| 前端守卫/登记测试定向复跑（修复后） | `timeFormatSingleSource.test.ts` **24 passed**；`desktopSilentFallback.test.ts` **62 passed**，exit 0 | `vitest-timeformat-final.log`、`vitest-silentfallback-final.log` |
| 浏览器端到端（Playwright/Cypress） | 仓库未配置独立浏览器 E2E 工程；端到端由后端 `tests/test_e2e.py`（4 用例，含在全量内）与前端页面/组件集成测试承担 | 见 §4 |
| 生产构建 | SPA → PyInstaller → Inno Setup 全流程完成；新安装包与主程序已生成并校验哈希 | 见 §5 |

## 2. 后端 pytest

### 2.1 最终全量

```
cd D:\code\XianyuHunter
.\.venv\Scripts\python.exe -m pytest -q -o addopts= -p no:cacheprovider --durations=20
```

结果：`3381 passed, 3 skipped, 660 warnings in 1551.28s (0:25:51)`，exit code 0。日志 `pytest-governance-final.log`。

说明：
- `-o addopts=` 关闭了 `pytest.ini` 默认附带的覆盖率参数以缩短全量时间，因此本轮未产出 Cobertura 报告（与 `sonar-scan-after.md` §0-G 中 `new_coverage=0.0%` 对应，属未采集而非覆盖率下跌）。
- 覆盖：`tests/` 全量，包括领域模块单元测试、FastAPI `TestClient` 路由/服务集成测试（`test_api_*.py`、`test_web_*.py` 等）、回放/对账/通知等回归用例，以及 `tests/test_e2e.py`。

### 2.2 发现并修复的失败

| 次序 | 结果 | 根因 | 修复与验证 |
|---|---|---|---|
| 第 1 轮全量（`pytest-governance-run1.log`） | 2 failed, 3379 passed, 3 skipped（1505.43s） | `backend/xianyu_hunter/web/routes/api_orders.py` 的 `_save_retry_event` 调用 `json.dumps`，但模块顶部缺少 `import json`；失败用例 `tests/test_replay_fr13.py::test_retry_success_writes_event`、`::test_retry_buyer_failure_writes_warning_event` | 在 `api_orders.py` 顶部补齐 `import json`；定向 `tests/test_replay_fr13.py` **22 passed in 90.68s**；随后重跑全量 **3381 passed, 3 skipped** |

### 2.3 本轮后端生产代码修复概览

21 个 Python 生产文件以真实重构消除高认知复杂度流程（拆分辅助函数、提前返回、收拢嵌套条件），并同步修正 `api_orders.py` 缺失导入。全部归入 `sonar-fix-summary.md` §7；`py_compile` 与定向测试、最终全量均通过。

## 3. 前端 vitest

### 3.1 最终全量（干净一轮）

```
cd D:\code\XianyuHunter\frontend
npx vitest run --pool=forks --maxWorkers=8 --reporter=basic
```

- 开始：2026-12-18 06:12:25；结束：07:25:21。
- 结果：

```
 Test Files  192 passed (192)
      Tests  1485 passed (1485)
   Duration  4374.98s (transform 60.63s, setup 918.88s, collect 27099.61s, tests 551.54s, environment 5444.61s, prepare 420.99s)
```

- 0 个失败文件、0 个失败用例，日志 `vitest-full-final.log`（ANSI 彩色输出）。

### 3.2 全量过程中暴露并修复的测试适配

两处均为 Sonar 驱动的真实组件重构之后，旧测试仍按旧源码形状/计数断言，非产品逻辑缺陷；测试更新保留原有语义守卫：

| 测试文件 | 旧断言失败原因 | 适配 |
|---|---|---|
| `frontend/src/utils/__tests__/timeFormatSingleSource.test.ts` | 登记表中 `NotifierChannels/index.tsx` 的 `'HH:mm'` 使用数为 3；重构后免打扰开始/结束共用 `QuietTimeField`，实际只剩 2 处 `.format('HH:mm')` | 登记值 3 → 2 并更新说明；定向 **24 passed** |
| `frontend/src/__tests__/desktopSilentFallback.test.ts` | 9 个静态守卫用例仍检查重构前的单文件源码形状：`AIConfig` 的 `disabled={!!failed.config}`、Chatbot Config 的 `onRetry={` 数量（6→8）、`reload(` 数量（7→3）、Evaluations/EvalRules 的 `dist.distFailed &&`、`SOURCE_LABELS` 配对正则与 `onRetry={loadDist}` 等 | 按拆分后的父子组件接线校正断言：`AIConfig` 校验 `failedConfig` 未知态走 `statusUnknown` 与 `Switch disabled`；Chatbot 校验 8 处 `onRetry`（6 入口 + 2 透传）、`onReload={reload}` / `onRefresh={loadAuditLogs}`、`\b(?:reload|onReload)\(` 计数 7；Evaluations/EvalRules 校验 wired 形状；`SOURCE_LABELS` 改为全文件 ledgerKeys/labelKeys 集合一致；定向 **62 passed** |

- 历史完整日志 `vitest-full-governance-run1.log` 完整记录了上一轮全量（6 workers）在第 105 个文件处暴露 `desktopSilentFallback` 9 个失败的现场；修复并在干净一轮全量中得到 192/192 全部通过。
- 另在 `frontend/src/test-setup.ts` 追加 `expect.extend(matchers)`，解决 `threads` 池复用 worker 时偶发 `Invalid Chai property: toBeInTheDocument`；最终全量采用 `--pool=forks` 隔离执行。

### 3.3 环境说明

前端全量 192 个 jsdom 测试文件的耗时主要在环境初始化与收集（collect 27099.61s 累计、setup 918.88s、实际测试体 551.54s），非测试失败或挂起；最终一轮进程正常退出（exit code 0，`192 passed (192)` 汇总完整）。

## 4. 端到端测试说明

仓库顶层与 `frontend/` 均未配置 Playwright / Cypress / WebdriverIO 等独立浏览器 E2E 工程（`package.json` 无相关依赖与脚本，无 `e2e/` 目录）。等价覆盖来自：

- **后端 E2E**：`tests/test_e2e.py` 的 4 个端到端用例（完整业务链路，FastAPI 应用内）随本轮全量 `3381 passed` 一起通过；
- **前后端集成**：后端 `tests/test_api_*.py`、`test_web_*.py` 等 TestClient 集成用例；前端 192 个文件 / 1485 个 Testing Library 组件与页面交互测试；
- **构建验证**：`scripts/build-exe.ps1` 真实完成 SPA 构建、PyInstaller 打包与 Inno Setup 安装包编译。

## 5. 生产构建验证

构建命令（2026-12-18 凌晨启动，06:33:58 全部阶段完成）：

```
set XH_VENV_BUILD_HOME=D:\code\XianyuHunter\.venv-build
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\build-exe.ps1 -SkipDeps
```

各阶段结果：

- SPA 构建成功（约 04:50）：`release\spa` 150 文件 / 5,086,321 bytes，并复制到 `release\xianyu-hunter\static\spa`；
- PyInstaller 打包成功（约 06:09）：输出 `Build complete!`，主程序 `release\xianyu-hunter\xianyu-hunter.exe`；
- [4.5] `sentence_transformers` 完整性检查 `[SKIP]`：183/183 子模块已完整收入 PYZ，无松散目录需修复；
- [5.4] Playwright Chromium：Lite 形态按设计跳过随包 Chromium；
- [5.5] sentence-transformers 模型：目标位置模型已存在，跳过下载；
- [5.6] 敏感信息扫描：执行并通过（流程继续进入安装包编译）；
- Inno Setup 6.7.3 编译成功：`Successful compile (454.859 sec)`；
- [7/7] 体积归因与基线更新完成；
- **唯一异常**：脚本尾部在 Windows PowerShell 5.1 中调用 `Get-FileHash` 时因本机 `PSModulePath` 环境报 `CommandNotFoundException`，脚本退出码为 1（与项目代码和产物无关）。随后用 PowerShell 7.6.4 按脚本原逻辑与同一 schema 重新计算哈希并生成侧车 `release\XianyuHunter-Setup-v0.4.20261216.1.build.json`（UTF-8 无 BOM、末尾换行），已校验 JSON 可解析且 `assets[0].sha256` / `size` 与安装包、`manifest.sha256` 与 manifest 文件一致。

| 产物 | 大小 | 校验 / 说明 |
|---|---|---|
| `release\xianyu-hunter\xianyu-hunter.exe` | 80,798,705 bytes（77.05 MiB） | PyInstaller 主程序，2026-12-18 06:09:27 |
| `release\XianyuHunter-Setup-v0.4.20261216.1.exe` | 282,173,224 bytes（269.1 MiB） | Inno Setup 安装包，2026-12-18 06:26:03；sha256 `af894cc1c157796cb212bd1df0f7a90e6bc837d6d8c99fbb17bf49fa99a6721a` |
| `release\XianyuHunter-Setup-v0.4.20261216.1.build.json` | 侧车 JSON（schema 1） | `built_at 2026-12-18T06:33:58.5057745+08:00`，`version 0.4.20261216.1`，`embedding_engine st`，`bundle_browser false`；asset sha256 同上；manifest sha256 `3517265e5d697d2334c10b4e8c22c98f0153ccb89ad411149d01532e4b6e317d` |
| `release\xianyu-hunter\bundle-manifest.json` | 196 bytes | `version 0.4.20261216.1`，`bundle_browser false`，`build_mode lite`，`built_at 2026-12-18T06:18:24.7342390+08:00`，sha256 同上 |
| `release\xianyu-hunter\static\spa\` | 5,086,321 bytes / 150 文件 | 本次 SPA 构建产物（与 `release\spa` 一致） |

- 本轮新产物已覆盖前次（基于旧提交）的同名安装包与主程序；旧大小/旧哈希不再适用。
- `release/` 已被 `.gitignore` 忽略，产物保留在本地构建目录供部署；构建脚本步骤 [2/7] 改写的 `requirements-lock.txt` 已 `git checkout` 还原，不纳入提交。