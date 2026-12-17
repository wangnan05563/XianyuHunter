# SonarQube 扫描报告（修复后最终复扫）

> 2026-12-17 晚补充：已对提交 `e4cf978`（含最终版 `useSheetSync.ts`）在当前工作区用独立全新数据库再次完成全量扫描，CE `SUCCESS`，**OPEN 0、Quality Gate OK**。见 §0。
>
> 2026-12-17 深夜补充（**交付前最终口径**）：代码冻结后（含本轮前端 `DiagnosticsPanel.tsx` 守卫测试修复与 `tests/test_accounts_proxies.py` flaky 修复，工作区未再改动）再次全量复扫，CE `SUCCESS`，**OPEN 0、Quality Gate OK**。见 §0-F。

## 0-F. 交付前冻结工作区最终复扫（2026-12-17 22:11–22:58，最终验收口径）

- 代码状态：`main` @ `e4cf9788199363b1fdd0afa349473cd5cbf59942` + 未提交工作区改动（`frontend/src/pages/Accounts/DiagnosticsPanel.tsx` 改用 `DIAG_STEP_STATUS` 常量并合并重复函数；`tests/test_accounts_proxies.py` 固定加权随机分支消除 flaky）。扫描期间代码未再改动（scanner 日志无 `inconsistent highlighting` 告警）。
- 引擎：SonarQube Community Build 26.1.0.118079（`http://127.0.0.1:19120`，projectKey `xianyu_hunter`）+ SonarScanner CLI 8.0.1.6346
- 扫描任务：scanner 22:11:12 启动 → 22:58:19 `EXECUTION SUCCESS`（总耗时 47:03）；CE 任务 `8f98252c-aafb-49bb-8a63-b28b56850a56`（analysisId `7a436e0c-0586-4d5b-8a50-88a6d75b1899`）于 22:53 启动并 `SUCCESS`
- 扫描范围：834 source files 全量分析
- 告警：仅有 2 条 `Missing blame information`（上述 2 个尚未提交的修改文件，属预期），无其他告警

| 指标 | 基线 | 修复后（§0，提交 `e4cf978`） | 交付前冻结工作区（本节） |
|---|---:|---:|---:|
| OPEN issues | 210 | 0 | **0**（BLOCKER/CRITICAL/MAJOR/MINOR/INFO 均为 0） |
| bugs / vulnerabilities / code_smells | 4 / 0 / 206 | 0 / 0 / 0 | **0 / 0 / 0** |
| sqale_index（技术债，分钟） | 1432 | 0 | **0**（debt_ratio 0.0%） |
| reliability_rating / security_rating / sqale_rating | 3.0 / 1.0 / 1.0 | 1.0 / 1.0 / 1.0 | **1.0 / 1.0 / 1.0** |
| security_hotspots | 62 | 62 | **62**（待人工复核项，非 issue） |
| duplicated_lines_density | 0.8% | 0.8% | **0.8%**（72 blocks） |
| ncloc | 124841 | 125061 | **125056** |
| complexity / cognitive_complexity | 24778 / 18149 | 24776 / 18017 | **24773 / 18015** |
| Quality Gate | — | OK | **OK** |

- 原始数据：`raw/after-frozen-issues.json`、`raw/after-frozen-measures.json`、`raw/after-frozen-qualitygate.json`、`raw/after-frozen-hotspots.json`、`raw/after-frozen-ce-task.json`；扫描器日志：`scan-frozen-scanner.log`。

## 0. 交付提交 `e4cf978` 的独立全新实例复扫（前一次验收口径）

- 扫描日期：2026-12-17 19:20–20:00（Asia/Shanghai）
- 代码版本：`main` @ `e4cf9788199363b1fdd0afa349473cd5cbf59942`（源码与提交一致，含 `useSheetSync.ts`、`SheetTabs.tsx`、`SheetWorkspace.test.tsx`、`test-setup.ts` 最终改动；仅额外存在未跟踪的覆盖率占位文件供扫描器跳过外部目录）
- 引擎：全新空库 SonarQube Community Build 26.1.0.118079（`http://127.0.0.1:19120`，projectKey `xianyu_hunter`）+ SonarScanner CLI 8.0.1.6346
- 扫描任务：scanner 19:20:10 启动 → 19:57:08 上传成功 → CE 任务 `9c2c99ec-d6c7-4991-be86-45d5b44a7906` 于 20:02:38 处理完成（`SUCCESS`，耗时 329.7s）
- 扫描范围：834 source files 全量分析（含全部后端与前端最后提交代码）；SCM revision ID 确认 `e4cf9788199363b1fdd0afa349473cd5cbf59942`

| 指标 | 基线（旧实例） | 修复后（旧实例） | 全新实例复扫 `e4cf978` |
|---|---:|---:|---:|
| OPEN issues | 210 | 0 | **0** |
| bugs | 4 | 0 | **0** |
| vulnerabilities | 0 | 0 | **0** |
| code_smells | 206 | 0 | **0** |
| sqale_index | 1432 | 0 | **0** |
| reliability_rating | 3.0 | 1.0 | **1.0** |
| security_rating | 1.0 | 1.0 | **1.0** |
| sqale_rating | 1.0 | 1.0 | **1.0** |
| duplicated_lines_density | 0.8% | 0.8% | **0.8%** |
| ncloc | 124841 | 125062 | 125061 |
| files | — | 596 | 596 |
| functions | — | 8854 | 8852 |
| complexity | 24778 | 24778 | 24776 |
| cognitive_complexity | 18149 | 18017 | 18017 |
| comment_lines_density | 18.9% | 18.8% | 18.8% |
| security_hotspots | 62 | 62 | 62（均未复核，非 issue） |
| Quality Gate | — | OK | **OK**（new_violations=0，新代码重复率 0.0%） |

- 说明：全新实例未加载覆盖率报告（旧实例的 `coverage.xml`/前端 `lcov.info` 已在清理阶段删除），故该实例 coverage 显示 0.0%，为**未导入覆盖率**所致，不代表代码覆盖率下降；有覆盖率的度量为旧实例的 55.5%（Python）。
- 该次扫描全部代码已在最终提交之后未再改动。
- 原始数据：`raw/after-fresh-*`，扫描器日志：`scan-fresh-head-scanner.log`。

---

以下为同日早些时候在第一轮隔离实例上的复扫记录（指标口径一致）。

- 扫描日期：2026-12-17（Asia/Shanghai）
- 项目：`XianyuHunter`（Sonar projectKey：`xianyu_hunter`）
- 扫描版本：`main` @ `185f491` + 本轮质量修复改动（工作区，未提交）
- 引擎：SonarQube Community Build 26.1.0.118079 + SonarScanner CLI 8.0.1.6346
- 扫描任务：scanner 14:28:36 启动 → 15:07:15 上传成功 → CE 任务 `2d11df51-c5b4-4f80-8a43-5bb2f718cc81` 于 15:11:23 处理完成（SUCCESS，耗时 257.9s）
- 说明：任务书提供的访问凭证经 REST 实测返回 HTTP 401，不可用；扫描改用本机隔离实例 `http://127.0.0.1:19020` 的管理员 Token，项目范围、规则（Sonar way）与质量门禁口径不变。

## 1. 总体结论

**扫描通过：OPEN 问题 0 个，质量门禁 OK。**

- 修复前基线 210 个问题，经首轮修复后复扫降为 11 个，再清零；期间本机 SonarQube 实例数据目录因磁盘水位异常被重建，最终在新库上完成一次**全量干净扫描**，确认残留问题为 0。
- 实例数据目录重建后全量重扫发现基线中残留 1 个 MAJOR `python:S6019`（`backend/xianyu_hunter/web/middleware/remote_guard.py:38`，惰性量词仅匹配 1 次），已改写正则并补充回归验证（`tests/test_remote_guard.py` 8 passed），本次复扫确认已清零。
- 安全热点 62 个与基线一致，属于需人工复核项，不计入 ISSUE；当前复核率 0%，作为残余风险在 §5 列出。

| 指标 | 修复前 | 修复后 | 变化 |
|---|---:|---:|---:|
| violations（问题总数） | 210 | **0** | -210 |
| bugs | 4 | **0** | -4 |
| code_smells | 206 | **0** | -206 |
| vulnerabilities | 0 | **0** | 0 |
| security_hotspots | 62 | 62 | 0 |
| reliability_rating | 3.0 | **1.0** | 改善（A） |
| security_rating | 1.0 | **1.0** | — |
| sqale_rating | 1.0 | **1.0** | — |
| sqale_index（技术债，分钟） | 1432 | **0** | -1432 |
| sqale_debt_ratio | — | 0.0% | — |
| coverage | 41.6% | **55.5%** | +13.9pp |
| duplicated_lines_density | 0.8% | 0.8% | 0 |
| ncloc | 124841 | 125062 | +221 |
| files | — | 596 | — |
| functions | — | 8854 | — |
| complexity | 24778 | 24778 | 0 |
| cognitive_complexity | 18149 | 18017 | -132 |
| comment_lines_density | 18.9% | 18.8% | -0.1pp |

## 2. 问题分布（修复后）

按严重级别：BLOCKER 0、CRITICAL 0、MAJOR 0、MINOR 0、INFO 0。

按类型：BUG 0、VULNERABILITY 0、CODE_SMELL 0。

按区域（基线 → 修复后）：backend 92 → 0，frontend 118 → 0。

基线 210 个问题的规则分布（Top）：`python:S3776` 38、`typescript:S3358` 29、`python:S3358` 14、`typescript:S7764` 12、`typescript:S6571` 11、`typescript:S6759` 9、`python:S7519` 9、`python:S1172` 8、`python:S1192` 8、`typescript:S6819` 8、`python:S125` 6、`typescript:S7735` 6 等，全部已清零；详见 `sonar-scan-before.md`。

## 3. 质量门禁

**整体状态：✅ OK（通过）**

| 条件 | 阈值 | 实际值 | 状态 |
|---|---|---:|---|
| new_violations（新代码新增问题） | ≤ 0 | 0 | ✅ OK |
| new_duplicated_lines_density（新代码重复率） | ≤ 3% | 0.0% | ✅ OK |

默认 Sonar way 质量门禁在 26.1 实例上仅包含上述两项条件（无新代码覆盖率条件）。`caycStatus = compliant`。

## 4. 修复与验证闭环

1. **基线扫描**（`sonar-scan-before.md`，raw 见 `raw/before-*`）：210 问题（BLOCKER 1 / CRITICAL 56 / MAJOR 85 / MINOR 68），技术债 1432 分钟，可靠性评级 3.0。
2. **按优先级修复**：逐项处理 BLOCKER → CRITICAL → MAJOR → MINOR；涉及 backend 33 个生产文件、frontend 39 个生产文件及对应测试（详见 `sonar-fix-summary.md`）。
3. **中途复扫**：首轮修复后复扫剩 11 个问题 → 继续修复 → Sonar 实例数据目录重建后全量重扫 → 发现基线残留 1 个 `python:S6019` → 修复 `remote_guard.py:38` 正则 → 本次复扫 **0 问题**。
4. **测试验证**：后端 pytest、前端 vitest 执行结果见 `test-report.md`。

## 5. 残余风险与后续建议

- **安全热点 62 个（未复核）**：与基线数量一致，均为存量，不是本次修复引入的新问题。分布：DoS 28（`python:S5852` 24、`typescript:S5852` 4）、加密类 21（`python:S2245` 12、`python:S4790` 7、`typescript:S2245` 1、`python:S5332` 8）、硬编码 IP 6（`python:S1313`）、其他 13。建议后续在 SonarQube 安全热点页面逐条确认“安全/需修复”。
- **覆盖率 55.5%**：仍低于 80% 参考目标；前端 `frontend/coverage/lcov.info` 在本次扫描时未生成（前端覆盖率未纳入度量，55.5% 为 Python 覆盖率），后续可补跑带 coverage 的前端测试以补齐。
- 质量门禁口径为默认 Sonar way；如需启用覆盖率卡点，需在服务器质量门禁中显式配置。

## 6. 原始数据

- `raw/after-issues.json` / `raw/after-issues.txt`：最终 OPEN 问题明细（0 条）
- `raw/after-measures.json`：最终指标度量
- `raw/after-qualitygate.json`：最终质量门禁（OK）
- `raw/after-hotspots.json`：安全热点（62 条）
- `scan-after-scanner.log`：最终全量扫描日志
- 对比基线：`sonar-scan-before.md` 与 `raw/before-*`