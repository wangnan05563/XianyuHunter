# XianyuHunter 文档中心

> 版本：v4.0（精简版）｜更新日期：2026-11-27
>
> 本目录只保留三类内容：**系统级高价值文档**、**未实现 / 待评审的 PRD**、**产品 DEMO 素材**。菜单级需求规格、详细设计、操作手册，以及评审、复盘、Sonar、构建验证等过程文档，已统一归档。

## 1. 核心文档

| 文档 | 用途 |
|---|---|
| [系统架构设计文档.md](./系统架构设计文档.md) | 当前代码对应的架构权威说明，含模块边界、运行时与关键链路 |
| [概要设计文档.md](./概要设计文档.md) | 系统整体概要设计，含业务域划分与主要流程 |
| [requirements.md](./requirements.md) | 系统级需求规格说明书（SRS） |
| [XianyuHunter-产品介绍.docx](./XianyuHunter-产品介绍.docx) | 对外产品介绍，含功能说明与产品截图 |

## 2. 开发与运维规范

| 文档 | 用途 |
|---|---|
| [编码规范.md](./standards/编码规范.md) | 前后端编码、命名、异常与测试约定 |
| [目录结构.md](./standards/目录结构.md) | 仓库目录职责与新增文件放置规则 |
| [部署指南.md](./standards/部署指南.md) | 开发、打包与部署流程 |
| [危险操作文案规范.md](./standards/危险操作文案规范.md) | 删除、清理、重置等高风险操作的文案与确认要求 |
| [VERSIONING.md](./standards/VERSIONING.md) | 版本号、发布资产与升级策略 |

## 3. 未实现 / 待评审 PRD 与专项评估

详见 [requirements/README.md](./requirements/README.md)。当前保留：

- [XianyuHunter三期 PRD.md](./requirements/XianyuHunter三期%20PRD.md)：状态「待评审，范围冻结中」，三期“可信自动化 / 价格情报 / 决策工作台”主线。
- [PRD-竞品对标优化-20261010.md](./requirements/PRD-竞品对标优化-20261010.md)：状态「部分落地，待收口」，P0 四件套已有代码与页面，剩余统一入口与评审项。
- [PRD-UX优化-20261018.md](./requirements/PRD-UX优化-20261018.md)：大部分 FR 已落地，保留用于追踪剩余 P2 与决策门条目。
- [闲鱼IM-WebSocket协议评估-20261110.md](./requirements/闲鱼IM-WebSocket协议评估-20261110.md)：IM 能力的前置协议评估，尚未实现。
- [打包体积优化评估报告-20261102.md](./requirements/打包体积优化评估报告-20261102.md)：发布体积基线、构成与优化依据。
- [功能盘点与可视化方案.md](./requirements/功能盘点与可视化方案.md)：功能全景盘点与可视化组织方案。

## 4. DEMO 素材

- [assets/demo/demo.html](./assets/demo/demo.html)：三期「猎手驾驶舱」单文件高保真 DEMO，内嵌 CSS/JS、无外部依赖，支持 `?page=` 与 `?theme=dark` 直达页面。
- [assets/product-shots/](./assets/product-shots/README.md)：12 张产品截图，覆盖任务、商品、评估、价格策略、订单、通知、移动端、客服、反爬、数据库等页面。
- [assets/brand/xianyu-hunter-brand.json](./assets/brand/xianyu-hunter-brand.json)：品牌色、字号与语义 token。
- [XianyuHunter-产品介绍.docx](./XianyuHunter-产品介绍.docx)：对外介绍文档，可直接用于演示或合作沟通。

## 5. 文档治理规则

1. `docs/` 不再承载按菜单拆分的三件套文档；功能实现以代码、接口与自动化测试为准，历史说明从归档中查阅。
2. 评审报告、复盘、Sonar 扫描、构建验证、发布证据、AI 工作流计划等**过程产物不入 `docs/`**，统一放入 `deliverables/` 或对应任务目录。
3. 新增 PRD 时必须在 [requirements/README.md](./requirements/README.md) 登记状态；已全部落地的 PRD 移入归档，不长期占用主目录。
4. DEMO 截图如因 UI 改版失效，应重新生成，不保留过期版本。

## 6. 归档与恢复

本轮清理（2026-11-27）的完整备份位于：

```text
../deliverables/docs-archive-2026-11-27/
```

归档保留原相对路径，并附带：

- `manifest-before.csv`：清理前 169 个文件的路径、大小、时间与 SHA256；
- `manifest-after.csv`：清理后 `docs/` 的 30 个文件清单；
- `ARCHIVE-README.md`：归档范围、目录映射与选择性恢复方法。

需要查阅菜单级需求规格、详细设计、操作手册或历史过程文档时，直接从上述归档目录按原路径打开即可。
