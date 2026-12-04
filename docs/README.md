# XianyuHunter 文档中心

> 版本：v4.1（精简版）｜更新日期：2026-11-29
>
> 本目录只保留三类内容：**系统级高价值文档**、**未实现 / 待评审的 PRD**、**产品 DEMO 素材**。菜单级需求规格、详细设计、操作手册，以及评审、复盘、Sonar、构建验证等过程文档不进入 `docs/`。

## 1. 核心文档

| 文档 | 用途 |
|---|---|
| [系统架构设计说明书-20261102.md](./系统架构设计说明书-20261102.md) | 当前代码对应的架构权威说明，含模块边界、运行时与关键链路 |
| [概要设计说明书-v3.0.md](./概要设计说明书-v3.0.md) | 系统整体概要设计，含业务域划分与主要流程 |
| [SRS-需求规格说明书-v2.0.md](./SRS-需求规格说明书-v2.0.md) | 系统级需求规格说明书（SRS） |
| [XianyuHunter-产品介绍.docx](./XianyuHunter-产品介绍.docx) | 对外产品介绍，含功能说明与产品截图 |

## 2. 开发与运维规范

| 文档 | 用途 |
|---|---|
| [编码规范.md](./standards/编码规范.md) | 前后端编码、命名、异常与测试约定 |
| [目录结构.md](./standards/目录结构.md) | 仓库目录职责与新增文件放置规则 |
| [部署指南.md](./standards/部署指南.md) | 开发、打包与部署流程 |
| [危险操作文案规范.md](./standards/危险操作文案规范.md) | 删除、清理、重置等高风险操作的文案与确认要求 |
| [版本控制流程.md](./standards/版本控制流程.md) | 版本号、发布资产与升级策略 |

## 3. 未实现 / 待评审 PRD 与专项评估

详见 [requirements/README.md](./requirements/README.md)。当前保留：

- [PRD-三期优化-20261128.md](./requirements/PRD-三期优化-20261128.md)：状态「待评审，范围冻结中」，三期“可信自动化 / 价格情报 / 决策工作台”主线。
- [PRD-竞品对标优化-20261010.md](./requirements/PRD-竞品对标优化-20261010.md)：状态「部分落地，待收口」，P0 四件套已有代码与页面，剩余统一入口与评审项。
- [PRD-UX优化-20261018.md](./requirements/PRD-UX优化-20261018.md)：大部分 FR 已落地，保留用于追踪剩余 P2 与决策门条目。
- [评估-闲鱼IM-WebSocket协议-20261110.md](./requirements/评估-闲鱼IM-WebSocket协议-20261110.md)：IM 能力的前置协议评估，尚未实现。

## 4. DEMO 素材

- [assets/demo/demo.html](./assets/demo/demo.html)：三期「猎手驾驶舱」单文件高保真 DEMO，内嵌 CSS/JS、无外部依赖，支持 `?page=` 与 `?theme=dark` 直达页面。
- [assets/product-shots/](./assets/product-shots/README.md)：12 张产品截图，覆盖任务、商品、评估、价格策略、订单、通知、移动端、客服、反爬、数据库等页面。
- [assets/brand/xianyu-hunter-brand.json](./assets/brand/xianyu-hunter-brand.json)：品牌色、字号与语义 token。
- [XianyuHunter-产品介绍.docx](./XianyuHunter-产品介绍.docx)：对外介绍文档，可直接用于演示或合作沟通。

## 5. 文档治理规则

1. `docs/` 不再承载按菜单拆分的三件套文档；功能实现以代码、接口与自动化测试为准，历史说明从原始交付包或备份中查阅。
2. 评审报告、复盘、Sonar 扫描、构建验证、发布证据、AI 工作流计划等**过程产物不入 `docs/`**，统一放入 `deliverables/` 或对应任务目录。
3. 新增 PRD 时必须在 [requirements/README.md](./requirements/README.md) 登记状态；已全部落地的 PRD 移出主目录，并按项目归档约定处理。
4. DEMO 截图如因 UI 改版失效，应重新生成，不保留过期版本。

## 6. 历史资料说明

历史菜单三件套与过程文档的约定归档路径为：

```text
../deliverables/docs-archive-2026-11-27/
```

当前工作区未包含该目录。如需查阅历史资料，请从原始交付包或备份中恢复；不要再将过程产物放入 `docs/`。
