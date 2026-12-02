# T06891 凭据加密落盘 — 处理结果

- 项目：XianyuHunter四期
- 任务：T06891「凭据加密落盘：账号 Cookie 与 cpolar authtoken 接入 secrets 通道」
- 来源：T06805 NFR-05 安全审计派生
- 实施提交：`d4cbac07ee7bb651d3b0ba5fd9a528ce364ccd89`
- 完成时间：2026-12-02

## 问题与根因

1. `cookies_{uid}.json`、`last_login_cookies.json` 直接以明文 JSON 落盘，未接 `infra/secrets.py`。
2. `browser-data/.../Cookies` 的 `encrypted_value` 列虽存在，但写入只用明文 `value`。
3. `config.yaml` 的 `tunnel.cpolar_authtoken` 明文保存，保存接口原样回写。
4. `secrets.py` 在 keyring 不可用时仅 base64，弱于 Windows 可用的 DPAPI。

## 实现

### Cookie 档案整文件加密

- 新增 `infra/secret_box.py`：Fernet 信封 `{"format":"xh-secret-box-v1","alg":"fernet","data":"..."}`。
- 数据密钥只存 secrets：`KEY_COOKIE_STORE_DATA=cookie_store_data_key`，首次使用自动生成。
- `cookie_store.write_cookie_payload/load_cookie_payload`：写入即密文；旧明文首次读取自动迁移；密文损坏/密钥不匹配 fail-closed 返回 `None`，不会把信封当 Cookie。
- 加密不可用时拒绝明文写入（`write_cookie_payload` 返回 False），不再静默降级。
- 所有旁路读者统一走 `load_cookie_payload`：`diagnostics.py`、`login_strategy.py`、`cookie_status.py`、`auth_query.py`、`unified_login.py`、`browser_login.py`、`scripts/auth_helper.py`。
- `scripts/browser_login.py` 写 `last_login_cookies.json` 改为 `write_cookie_payload`，失败直接抛错。

### Chromium SQLite `encrypted_value`

- 新增 `web/services/chrome_cookie_crypt.py`：从 `browser-data/Local State` 读取 `os_crypt.encrypted_key`，去掉 `DPAPI` 前缀后用 Windows DPAPI 解出 AES-256-GCM 主密钥。
- `cookie_db.upsert_cookie/batch_upsert_cookies` 支持可选 `aes_key`：有密钥时写 `v10` 密文到 `encrypted_value`、`value` 留空；无密钥时保持明文并 warning。
- `cookie_store._sync_to_sqlite` 自动读取主密钥并传入；`cookie_inject._process_cookie_row` 支持 v10 解密回读。
- 不把应用层 Fernet 密文写进 Chromium 列，避免浏览器/Worker 原生读取失败。

### cpolar authtoken

- 新增 `web/services/tunnel_credentials.py`：`get_cpolar_authtoken` 优先 secrets，旧 YAML 明文兜底；`save_cpolar_authtoken` 只写 secrets。
- `TunnelService._ensure_provider` 从 secrets 取 token。
- `GET /api/tunnel/config` 从 secrets 读并保持末 4 位掩码。
- `POST /api/tunnel/config` 与 `_save_tunnel_field` 不再向 YAML 写 `cpolar_authtoken`；保存时把 token 写入 secrets。
- `POST /api/tunnel/start` 启动前执行一次性清理：secrets 已有 token 时删除 YAML 历史明文键。GET 保持只读，不产生写副作用。

### secrets fallback 强化

- `secrets.py` 新增 `KEY_CPOLAR_AUTHTOKEN`、`KEY_COOKIE_STORE_DATA`。
- keyring 不可用时，Windows 优先 `dpapi:` 前缀的 DPAPI 加密，DPAPI 不可用才 `b64:`；兼容历史无前缀 base64。
- `_SENSITIVE_KEYS` 增补 `cookie_store_data_key`，防止 `/api/config/raw`、`/export` 明文外泄。

## 测试

执行命令（清空 `PYTHONPATH`/`PYTHONPYCACHEPREFIX`，关闭项目默认 addopts）：

```powershell
python -m pytest tests/test_cookie_archive_encryption.py tests/test_chrome_cookie_crypt.py tests/test_tunnel_token_secret.py `
  tests/test_secrets.py tests/test_sensitive_keys_coverage.py tests/test_health_unified.py `
  tests/test_cookie_store_multi_user.py tests/test_cookie_import_endpoint.py tests/test_api_anticrawl.py `
  tests/test_cookie_layer_sync_fix.py tests/test_tunnel_save_receipt.py tests/test_api_tunnel.py `
  tests/test_tunnel_service.py tests/test_cookie_inject_routes.py tests/test_browser_login_launch.py `
  tests/test_auth_me_scan_throttle.py tests/test_auth_me_identity_from_cookie_unb.py `
  tests/test_auth_userinfo_refresh_fallback.py tests/test_auth_middleware_mu2.py tests/test_unified_login_mu2.py `
  -p no:cov -o addopts= -q
```

结果：两批分别 `279 passed`、`111 passed`；最终将两批合并为一次运行复核，`390 passed`（日志 `t06891-pytest.log` 为合并运行记录）。第二批测试文件：
`test_cookie_sync_scheduler.py`、`test_login_cookie_injection.py`、`test_cookie_rotator.py`、`test_navbar_cookie_user_resolution.py`、`test_cookie_samesite.py`、`test_cookie_status_invalid_fields.py`、`test_cookie_unb_expires_skip.py`、`test_cookie_renew_sync.py`、`test_cookie_health_browser_fallback.py`、`test_live_search_cookies.py`、`test_browser_import_integration.py`、`test_browser_profile.py`，均位于 `tests/`。

新增覆盖：
- `tests/test_cookie_archive_encryption.py`：密文落盘、旧明文迁移、篡改 fail-closed、list/dict 往返。
- `tests/test_chrome_cookie_crypt.py`：v10 往返、v20 不解密、SQLite 加密列/明文回退、Local State 主密钥解析。
- `tests/test_tunnel_token_secret.py`：secrets 读写、保存不回写 YAML、启动前清理历史明文键。

## 已知边界

- cpolar 历史 YAML 明文只在显式保存配置或启动隧道时清理；`GET /api/tunnel/config` 仍保持只读，不会因查看配置而产生写副作用。
- Chromium `encrypted_value` 仅在能读取 `Local State` 主密钥时启用；无密钥（如无 browser-data 或受限环境）时保持明文并记录 warning，不会伪造 Chromium 密文。
- 本任务不涉及前端 UI 变更，未执行浏览器实测；上述测试为后端/脚本层回归。
