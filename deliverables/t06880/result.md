## 根因

FR-30 要求提供提案审批中心，但前端只存在后端 `/api/v3/proposals` 契约，缺少可操作的审批页面：

- 无法按状态查看提案列表与详情；
- 无法展示服务端已脱敏的 diff、影响范围与撤销方式；
- 无法用一次性令牌确认，也无法拒绝提案；
- 409/403/410 等状态没有中文提示，令牌也没有到期倒计时。

## 影响范围

- 前端路由：`frontend/src/App.tsx` 新增 `/proposals` 页面入口。
- 工作区注册：`frontend/src/components/SheetWorkspace/sheetRegistry.tsx` 注册 `/proposals`（该行已随 T06904 文案提交进入 HEAD，本任务未重复改写）。
- 侧栏菜单：`config/menu_registry.yaml` 新增「提案审批」菜单项（config 分组，sort_order 109）。
- 新增页面：`frontend/src/pages/Proposals/`。
- 新增 API 客户端：`frontend/src/api/proposals.ts`。
- 不修改后端；页面不执行提案、不本地推算 diff/impact/undo、不持久化确认令牌。

## 修复（绝对路径与改动点）

1. `D:\code\otherProjects\XianyuHunter\frontend\src\api\proposals.ts`（新建）
   - 定义 `Proposal`、`ProposalDiffItem`、`ProposalUndo`、`ProposalStatus` 类型。
   - 封装 `list(status?, limit?)`、`get(id)`、`generate(payload)`、`confirm(id, token)`、`reject(id)`。
   - `generate` 返回一次性 `confirm_token`，但页面不读取、不保存。
2. `D:\code\otherProjects\XianyuHunter\frontend\src\pages\Proposals\index.tsx`（新建）
   - AntD Card/Table/Drawer/Descriptions 列表与详情；状态筛选支持全部/pending/expired/executed/rejected/failed。
   - 详情渲染后端返回的 diff（path/op/old/new）、impact、undo（method/task/items/backup/originals）、result/error_message。
   - pending 提案显示一次性令牌输入、剩余秒数倒计时、确认执行与 Popconfirm 拒绝。
   - 本地已过期时禁用确认/拒绝并提示重新生成；确认成功清空令牌并即时刷新列表与详情。
   - 错误提示优先取后端 `detail`，缺省按 403/409/410/404 映射中文文案。
   - `utcDate` 为无时区的后端 naive UTC 时间补 `Z` 后再按本地时区展示，避免倒计时偏 8 小时。
3. `D:\code\otherProjects\XianyuHunter\frontend\src\pages\Proposals\copy.ts`（新建）
   - 页面独立文案与状态/类型/操作/错误兜底映射；不依赖仍在迁移中的全局 locales 层。
4. `D:\code\otherProjects\XianyuHunter\frontend\src\api\__tests__\proposals.test.ts`（新建）
   - 5 个用例覆盖 list 查询参数、get 路径编码、confirm 请求体、reject 无请求体、generate 返回令牌。
5. `D:\code\otherProjects\XianyuHunter\frontend\src\pages\Proposals\__tests__\proposalsPage.test.tsx`（新建）
   - 6 个用例覆盖三态渲染、详情 diff/impact/undo、确认成功刷新、409/410/403 中文兜底、410 不误报成功、拒绝刷新、本地过期禁用。
   - `afterEach` 调用 `message.destroy()`，清理 antd 通知定时器，避免 jsdom 销毁后触发 `window is not defined` 的未处理错误。
6. `D:\code\otherProjects\XianyuHunter\frontend\src\App.tsx`（改 3 行）
   - 增加 `Proposals` 懒加载与 `proposals` 子路由。
7. `D:\code\otherProjects\XianyuHunter\config\menu_registry.yaml`（改 7 行）
   - 增加 proposals 菜单、`/proposals`、`AuditOutlined`、sort_order 109、config 分组。

## 验证（实测证据）

- TypeScript：`node ...\typescript\bin\tsc -b frontend\tsconfig.json --pretty false` → `TSC_EXIT=0`。
- ESLint：`eslint src/pages/Proposals src/api/proposals.ts src/api/__tests__/proposals.test.ts --max-warnings=0` → `ESLINT_EXIT=0`。
- API 单测：`src/api/__tests__/proposals.test.ts` → 5 passed。
- 页面单测：`src/pages/Proposals/__tests__/proposalsPage.test.tsx` → 6 passed，`VITEST_EXIT=0`，耗时约 249.56s（collect 203.38s）。
- 两文件合并运行：2 files passed，11 tests passed；但首轮末尾因 antd 通知定时器在 jsdom 销毁后触发未处理异常导致 exit 1，已用 `message.destroy()` 修复并单独复跑页面测试至 exit 0。
- jsdom 的 `getComputedStyle() with pseudo-elements` 提示为测试环境限制，不影响断言。
- 未做真实浏览器 UI 实测；本任务保持 `verified=false`。

## 本次回写

- 实施提交：`24a43016f16567b2aeaa26e5bd4df7b5f90261e5`
- 结果文档：`D:\code\otherProjects\XianyuHunter\deliverables\t06880\result.md`（独立文档提交）

## 已知边界

- 只覆盖前端审批页与 API 客户端；真实浏览器中的样式、焦点与网络联调未验证。
- 页面不提供 generate 入口，生成提案仍由后端/其他调用方发起；API 客户端保留 `generate` 能力供后续接入。
- 不修改 T06904 正在迁移的 `frontend/src/locales`，页面文案使用独立 `copy.ts`。
- 令牌仅保存在组件内存，关闭详情即清空；不写 localStorage、sessionStorage 或日志。
- 后端 `expires_at` 若未来改为带时区 ISO，`utcDate` 的兼容逻辑仍然成立。
