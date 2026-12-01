# T06808 需求追溯与覆盖核对报告（9 条）

日期：2026-12-01 ｜ 数据源：mtask 需求矩阵（53 行全量）+ 代码证据 grep + 四期收口台账（T06782~T06807）

## 逐条结论

| 需求 | 矩阵现状 | 实际承接 | 判定 |
|---|---|---|---|
| NFR-09 兼容 | todo，仅挂本核对计划 | 浏览器宽度/缩放矩阵已证（T06806 1440/1280/390+125%）；Windows 10/11 双系统 + Edge/Chrome 双浏览器实机矩阵未做 | **缺口**→派生【缺环境】实机矩阵单 |
| NFR-12 可观测性 | todo，仅挂本核对计划 | trace_id 已贯穿（infra/request_context.py、modules/replay.py、repo_events.py）；关键事件回放=FR-13/T06791；诊断包一键导出=web/routes/api_diagnostics.py（脱敏 T06799）；故障注入三类=T06804 测试 | **大部分已承接**（归属应补挂 T06791/T06804 计划）；剩余缺口：正式「故障演练」流程与观测面板→派生单 |
| NFR-14 国际化 | todo，仅挂本核对计划 | 无 locales/i18n 目录；中文文案散落组件（如 Dashboard/index.tsx:296） | **缺口**（本期仅简中成立，但「文案集中管理/不散落」未达）→派生文案集中化登记单 |
| FR-35 IM WebSocket | todo | PRD §4.4 明示本期不做；前置评估文档 闲鱼IM-WebSocket协议评估-20261110.md 在册 | 归属明确=backlog，无需本期计划 |
| FR-36 原生客户端 | todo | PRD 明示优先 PWA（已落 T06800/01），原生仅 P2 轻客户端 | 归属明确=backlog |
| FR-37 开放 API/Webhook | todo | 后端无 webhook 路由（仅 config/container 出现字样）；本期未实现（符合边界） | 归属明确=backlog |
| FR-38 Docker 无头版 | todo | 无 Dockerfile/docker-compose（符合本期不做） | 归属明确=backlog |
| FR-39 团队角色共享 | todo | 单机单用户模型（NFR-05/06 owner 校验已做），多用户隔离未启动 | 归属明确=backlog |

## 关联补登建议（本单边界内已执行的核对动作）

矩阵中上述 9 行目前唯一 linkedPlan 是本核对计划（7a195287）——属「追溯挂点占位」。NFR-12 建议在矩阵侧由五期计划负责人补挂实际承接计划（T06791/T06804 对应 plan id 已在台账）；FR-35~39 建议打包进五期立项评审（派生单登记）。

## 汇总

- 已承接（含部分）：NFR-12（缺演练尾巴）
- 本期口径成立、登记为 backlog：FR-35/36/37/38/39（PRD §4.4 明文依据）
- 登记缺口并派生：NFR-09 实机矩阵【缺环境】、NFR-12 故障演练补全、NFR-14 文案集中化、§4.4 backlog 五期立项评审打包单
