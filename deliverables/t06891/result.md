## 根因

T06805 / NFR-05 审计确认三类明文落盘：

1. 账号 Cookie：`web/services/cookie_store.py` 直接写 `cookies_{uid}.json`、`last_login_cookies.json` 明文 JSON；`web/services/cookie_db.py` 的 `encrypted_value` 列存在但写入只用明文 `value`；均未接 `infra/secrets.py`。
2. 隧道 token：`web/routes/api_tunnel.py` 把 `tunnel.cpolar_authtoken` 原样写回 `config.yaml`，`web/services/tunnel_service.py` 直接从配置读明文。
3. fallback 弱保护：`infra/secrets.py` 在 keyring 不可用时仅 base64，Windows 未利用 DPAPI。

## 影响范围

- Cookie 主档案、公共导出 `last_login_cookies.json`、`browser-data/.../Cookies` SQLite。
- 所有直接读 Cookie JSON 的旁路：`modules/diagnostics.py`、`modules/login_strategy.py`、`web/services/cookie_status.py`、`web/routes/auth_query.py`、`web/routes/unified_login.py`、`web/routes/browser_login.py`、`scripts/auth_helper.py`。
- 浏览器登录子进程写 `last_login_cookies.json`：`scripts/browser_login.py`。
- cpolar 配置读写与隧道启动：`web/routes/api_tunnel.py`、`web/services/tunnel_service.py`。
- 配置脱敏清单：`web/routes/api_config.py`。

## 修复（绝对路径与改动点）

1. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\infra\secrets.py`
   - 新增 `KEY_CPOLAR_AUTHTOKEN`、`KEY_COOKIE_STORE_DATA` 并纳入 `list_keys`。
   - fallback 改为 Windows DPAPI 优先（`dpapi:` 前缀），DPAPI 不可用才 `b64:`；兼容历史裸 base64；新增 `dpapi_unprotect`。
2. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\infra\secret_box.py`（新建）
   - Fernet 整档加密信封 `xh-secret-box-v1`；数据密钥只存 secrets；解密失败 fail-closed。
3. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\cookie_store.py`
   - 新增 `write_cookie_payload` / `load_cookie_payload` / `_atomic_write_json`。
   - `_write_json` 写入即密文；`_read_json` 透明解密；旧明文首次读取自动迁移；加密不可用时拒绝明文写入。
4. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\chrome_cookie_crypt.py`（新建）
   - 从 `browser-data/Local State` 读取 DPAPI 保护的 AES 主密钥，实现 Chromium v10 AES-256-GCM 加解密。
5. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\cookie_db.py`
   - `upsert_cookie/batch_upsert_cookies` 支持 `aes_key`；有密钥时写 `encrypted_value`、`value` 留空，无密钥保持明文。
6. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\cookie_store.py::_sync_to_sqlite`
   - 自动读取 Chromium 主密钥并传入批量 upsert。
7. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\cookie_inject.py`
   - `_process_cookie_row` 支持 v10 解密；`_query_cookie_db` 读取主密钥后回读加密列。
8. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\tunnel_credentials.py`（新建）
   - `get_cpolar_authtoken` secrets 优先、旧 YAML 兜底；`save_cpolar_authtoken` 只写 secrets。
9. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_tunnel.py`
   - GET 从 secrets 读 token；POST 不再向 YAML 写 token；`_save_tunnel_field` 对 token 只写 secrets；启动前 `_purge_legacy_cpolar_token` 删除历史明文键。
10. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\tunnel_service.py`
    - `_ensure_provider` 从 secrets 取 cpolar token。
11. 旁路读者统一改 `load_cookie_payload`：
    - `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\modules\diagnostics.py`
    - `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\modules\login_strategy.py`
    - `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\services\cookie_status.py`
    - `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\auth_query.py`
    - `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\unified_login.py`
    - `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\browser_login.py`
    - `D:\code\otherProjects\XianyuHunter\scripts\auth_helper.py`
12. `D:\code\otherProjects\XianyuHunter\scripts\browser_login.py`
    - `last_login_cookies.json` 改为 `write_cookie_payload` 加密写，写入失败抛错。
13. `D:\code\otherProjects\XianyuHunter\backend\xianyu_hunter\web\routes\api_config.py`
    - `_SENSITIVE_KEYS` 增补 `cookie_store_data_key`。
14. 测试：
    - 新建 `tests/test_cookie_archive_encryption.py`、`tests/test_chrome_cookie_crypt.py`、`tests/test_tunnel_token_secret.py`。
    - `tests/conftest.py` 增加 autouse secrets 隔离。
    - 修正 `tests/test_health_unified.py`、`tests/test_api_anticrawl.py`、`tests/test_cookie_import_endpoint.py`、`tests/test_cookie_layers_sync_repro.py` 对明文档案的直接解析。

## 验证（实测证据）

- 命令（清空 `PYTHONPATH` / `PYTHONPYCACHEPREFIX`，关闭项目默认 addopts）：
  `python -m pytest <32 个 Cookie/登录/隧道/安全测试文件> -p no:cov -o addopts= -q`
- 结果：`390 passed, 199 warnings in 171.96s`。
- 覆盖：Cookie 密文落盘/旧明文迁移/篡改 fail-closed、Chromium v10 加解密与 SQLite 加密列、cpolar token 不回写 YAML、统一登录/健康度/反爬/浏览器导入回归。
- 完整日志：`D:\code\otherProjects\XianyuHunter\deliverables\t06891\t06891-pytest.log`。
- 前端未改动，无 UI 实测。

## 本次回写

- 实施提交：`d4cbac07ee7bb651d3b0ba5fd9a528ce364ccd89`
- 结果文档提交：`29141124e1a04a565569101adea1b4c85a2e8d5e`
- 已通过 `mtask_link_git_commit` 关联本任务。
- 结论归并回母单 T06805，随后将本派生单标注 done。

## 已知边界

- cpolar 历史 YAML 明文只在显式保存配置或启动隧道时清理；`GET /api/tunnel/config` 保持只读，不产生写副作用。
- Chromium `encrypted_value` 仅在读取到 `Local State` 主密钥时启用；无密钥时保持明文并 warning，不伪造 Chromium 密文。
