"""FR-16 统一诊断与自愈编排引擎（T06793）。

口径：
- 聚合「多档案 freshness」：CookieStore JSON 档案、DB user_cookies 档案、
  登录会话档案（users 表）、浏览器 Cookie 层（cookie_rotator，可选注入）。
- 可自愈的先自愈：按低成本→高成本编排（token 续期 → Cookie 层同步恢复 → 自动重登），
  每个步骤记录 {step, status, detail, duration_ms}，一次调用只执行一遍——
  不静默重试，失败即带可读原因进报告，由用户决定是否再跑。
- 不可自愈的给下一步：每条 issue 携带 next_step 文案。
- 全过程审计：报告（含步骤明细）落 events 表 type=diagnostics.run。
- 自愈原语通过 healer 注入（默认惰性接线 login_orchestrator），
  本模块不改变 login_orchestrator 等既有自愈的生产口径。
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import text as sa_text

from xianyu_hunter.infra.logger import get_logger
from xianyu_hunter.modules.token_renewer import TokenInfo

logger = get_logger()

DIAG_VERSION = "fr16-v1"
DIAG_EVENT_TYPE = "diagnostics.run"
DIAG_EVENT_STAGE = "diagnose"

# 档案 freshness 阈值（秒）：超过视为陈旧。会话/档案类取宽松口径，
# _m_h5_tk 单独用 token_renewer 的 ttl_sec=1200 判定（同一事实源）
PROFILE_STALE_SEC = 24 * 3600
TOKEN_TTL_SEC = 1200

# 关键 identity cookie（与 CookieManagementConfig.key_cookies 同名单，默认兜底）
DEFAULT_KEY_COOKIES = ("_m_h5_tk", "_m_h5_tk_enc", "unb", "sgcookie", "cookie2", "lg2")

# issue 代码 → 自愈步骤；不在表内即「不可自愈」，只给下一步
HEAL_STEP_FOR_ISSUE = {
    "token_stale": "token_renew",
    "layers_desync": "layers_sync",
    "session_expired": "relogin",
}

# 自愈步骤的低成本→高成本执行顺序（heal 按此序，仅跑被 issue 触发的步骤）
STEP_ORDER = ("token_renew", "layers_sync", "relogin")

STEP_LABELS = {
    "token_renew": "续期 MTOP token",
    "layers_sync": "从档案同步恢复 Cookie 层",
    "relogin": "触发自动重登",
}

NEXT_STEP_TEXT = {
    "file_missing": "在「账号与风控」页重新登录或导入 Cookie，生成 CookieStore 档案",
    "identity_missing": "登录态缺少关键身份 Cookie（unb 等），需重新登录该账号",
    "token_stale": "执行一次自愈续期；若反复过期，检查系统时钟与网络",
    "layers_desync": "执行一次自愈同步；若持续漂移，重启服务让 Cookie 层重建",
    "db_empty": "该账号在数据库中无 Cookie 记录，需重新登录",
    "session_expired": "账号已被标记登录过期，需人工重新扫码登录（自愈重登失败时唯一路径）",
    "session_disabled": "账号已禁用，需重新添加账号",
    "profile_stale": "档案超过 24 小时未刷新，先跑一次任务或执行自愈",
    "layers_unknown": "浏览器 Cookie 层状态不可得（服务未启动浏览器），先启动采集会话",
    "layers_invalid": "浏览器 Cookie 层失效，执行自愈同步；不行则重新登录",
}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _age_sec(dt: datetime | None, now: datetime) -> float | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return max(0.0, (now - dt).total_seconds())


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _parse_dt(v: Any) -> datetime | None:
    """raw SQL 取回的 datetime 是字符串（SQLite 无原生日期类型），统一转 naive UTC"""
    if isinstance(v, datetime):
        dt = v
    elif v is None:
        return None
    else:
        try:
            dt = datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _read_file_cookies(user_id: str, cookie_dir: str | Path | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """读 CookieStore JSON 档案，返回 (元信息, cookie 列表)；文件不存在 exists=False"""
    from xianyu_hunter.web.services.cookie_store import _cookie_json_path, load_cookie_payload
    path = Path(cookie_dir) / Path(_cookie_json_path(user_id)).name if cookie_dir else _cookie_json_path(user_id)
    if not path.exists():
        return {"exists": False, "path": str(path)}, []
    try:
        # 必须在读取前取 mtime：load_cookie_payload 会把旧明文档案迁移为密文，
        # 迁移重写文件会刷新 mtime，若读取后再取会把「档案陈旧」误判为「刚刚更新」，
        # 导致层漂移（layers_desync）永远检测不到。
        mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).replace(tzinfo=None)
        data = load_cookie_payload(path)
        if data is None:
            return {"exists": True, "path": str(path), "mtime": None, "error": "cookie archive decrypt failed"}, []
        cookies = data.get("cookies") if isinstance(data, dict) else data
        return {"exists": True, "path": str(path), "mtime": mtime}, list(cookies or [])
    except (OSError, ValueError) as exc:
        return {"exists": True, "path": str(path), "mtime": None, "error": str(exc)}, []


def _read_db_cookies(repo, user_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with repo.engine.connect() as conn:
        rows = conn.execute(sa_text(
            "SELECT name, value, expires, updated_at FROM user_cookies WHERE user_id=:uid"
        ), {"uid": user_id}).fetchall()
    cookies = [{"name": r[0], "value": r[1], "expires": r[2], "updated_at": r[3]} for r in rows]
    updated = [p for p in (_parse_dt(r[3]) for r in rows) if p is not None]
    latest = max(updated) if updated else None
    return {"count": len(rows), "latest_updated_at": latest}, cookies


def _key_coverage(cookies: list[dict[str, Any]], key_names: tuple[str, ...]) -> list[str]:
    present = {str(c.get("name") or "") for c in cookies}
    return [k for k in key_names if k not in present]


def _token_profile(cookies: list[dict[str, Any]]) -> dict[str, Any]:
    tk = next((c for c in cookies if c.get("name") == "_m_h5_tk"), None)
    value = str((tk or {}).get("value") or "")
    if not value:
        return {"found": False}
    try:
        info = TokenInfo.from_cookie_value(value)
        return {"found": True, "age_seconds": info.age_seconds(),
                "expired": info.is_expired(TOKEN_TTL_SEC)}
    except Exception:  # noqa: BLE001 - 值格式异常按过期处理，原因可读
        return {"found": True, "age_seconds": None, "expired": True,
                "error": "_m_h5_tk 值无法解析时间戳"}


def collect_profiles(repo, user_id: str, *, cookie_dir: str | Path | None = None,
                     layers_provider: Callable[[], list[dict[str, Any]]] | None = None,
                     key_cookies: tuple[str, ...] = DEFAULT_KEY_COOKIES,
                     now: datetime | None = None) -> dict[str, Any]:
    """聚合该账号的多档案 freshness 与关键 Cookie 覆盖，输出原始档案数据。"""
    now = now or _now()
    file_meta, file_cookies = _read_file_cookies(user_id, cookie_dir)
    db_meta, db_cookies = _read_db_cookies(repo, user_id)

    with repo.engine.connect() as conn:
        u = conn.execute(sa_text(
            "SELECT status, last_login_at, last_active_at FROM users WHERE user_id=:uid"
        ), {"uid": user_id}).fetchone()

    layers: list[dict[str, Any]] | None = None
    if layers_provider is not None:
        try:
            layers = layers_provider()
        except Exception as exc:  # noqa: BLE001
            layers = [{"error": str(exc)}]

    return {
        "file": {**file_meta, "count": len(file_cookies),
                 "missing_key": _key_coverage(file_cookies, key_cookies),
                 "token": _token_profile(file_cookies)},
        "db": {**db_meta,
               "missing_key": _key_coverage(db_cookies, key_cookies),
               "latest_age_sec": _age_sec(db_meta["latest_updated_at"], now)},
        "session": {
            "exists": u is not None,
            "status": u[0] if u else None,
            "last_login_age_sec": _age_sec(_parse_dt(u[1]), now) if u else None,
            "last_active_age_sec": _age_sec(_parse_dt(u[2]), now) if u else None,
        },
        "layers": layers,
        "cookies_source": file_cookies or db_cookies,
    }


def _diagnose_file(f: dict[str, Any], now: datetime, add) -> None:
    """文件档案层诊断：缺失/读取失败/缺关键 Cookie/过期/stale token。"""
    if not f["exists"]:
        add("file_missing", "critical", "file", "CookieStore JSON 档案不存在")
        return
    if f.get("error"):
        add("file_missing", "critical", "file", f"档案读取失败：{f['error']}")
    if f.get("missing_key"):
        add("identity_missing", "critical", "file",
            f"档案缺少关键 Cookie：{'、'.join(f['missing_key'])}")
    if f.get("mtime") is not None:
        age = _age_sec(f["mtime"], now)
        if age and age > PROFILE_STALE_SEC:
            add("profile_stale", "warning", "file", f"档案已 {round(age / 3600)} 小时未更新")
    tk = f.get("token") or {}
    if tk.get("found") and tk.get("expired"):
        add("token_stale", "warning", "file",
            tk.get("error") or f"_m_h5_tk 已超 {TOKEN_TTL_SEC // 60} 分钟 TTL")


def _diagnose_db(d: dict[str, Any], f: dict[str, Any], now: datetime, add) -> None:
    """DB 档案层诊断与 DB/文件漂移。"""
    if d["count"] == 0:
        add("db_empty", "critical", "db", "数据库无该账号 Cookie 记录")
    elif d.get("missing_key"):
        add("identity_missing", "warning", "db",
            f"DB 档案缺少关键 Cookie：{'、'.join(d['missing_key'])}")
    # DB 比文件新 → 浏览器层可能未同步落盘
    if not f["exists"] or f.get("error") or not d["count"] or d["latest_age_sec"] is None:
        return
    file_age = _age_sec(f["mtime"], now)
    if file_age is not None and d["latest_age_sec"] + 60 < file_age:
        add("layers_desync", "warning", "db",
            "DB 档案比 JSON 档案新，Cookie 层与档案已漂移")


def _diagnose_session(s: dict[str, Any], add) -> None:
    """账号会话状态诊断。"""
    if not s["exists"]:
        add("identity_missing", "critical", "session", "users 表无该账号")
    elif s["status"] == "expired":
        add("session_expired", "critical", "session", "账号状态：登录过期")
    elif s["status"] == "disabled":
        add("session_disabled", "critical", "session", "账号状态：已禁用")


def _diagnose_layers(lay: list[dict[str, Any]] | None, add) -> None:
    """浏览器 Cookie 层诊断。"""
    if lay is None:
        add("layers_unknown", "info", "layers", "浏览器 Cookie 层状态不可得（未启动采集会话）")
        return
    invalid = [x for x in lay if x.get("valid") is False]
    if invalid:
        add("layers_invalid", "warning", "layers",
            f"Cookie 层失效：{'、'.join(str(x.get('name')) for x in invalid[:4])}")


def diagnose(profiles: dict[str, Any], *, now: datetime | None = None) -> list[dict[str, Any]]:
    """由档案数据派生问题清单：每条含严重度、可否自愈、对应步骤、下一步文案。"""
    now = now or _now()
    issues: list[dict[str, Any]] = []

    def add(code: str, severity: str, profile: str, reason: str) -> None:
        issues.append({
            "code": code, "severity": severity, "profile": profile, "reason": reason,
            "self_healable": code in HEAL_STEP_FOR_ISSUE,
            "step": HEAL_STEP_FOR_ISSUE.get(code),
            "next_step": NEXT_STEP_TEXT.get(code, "联系维护者补充处理路径"),
        })

    f = profiles["file"]
    _diagnose_file(f, now, add)
    _diagnose_db(profiles["db"], f, now, add)
    _diagnose_session(profiles["session"], add)
    _diagnose_layers(profiles["layers"], add)

    order = {"critical": 0, "warning": 1, "info": 2}
    issues.sort(key=lambda i: order.get(i["severity"], 9))
    return issues


def _default_healer() -> dict[str, Callable[[], Any]]:
    """接线既有自愈原语（惰性 import，不改变 login_orchestrator 的生产口径）"""
    import asyncio

    from xianyu_hunter.modules.login_orchestrator import get_orchestrator
    orch = get_orchestrator()

    def _has_loop() -> bool:
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    def token_renew():
        # 续期是异步原语：路由 sync def 走线程池时无运行循环，可直接 asyncio.run；
        # 已在事件循环内则调度后台任务，编排层返回「scheduled」标记
        if _has_loop():
            asyncio.get_running_loop().create_task(
                orch._token_renewer.check_and_renew())
            return "scheduled"
        return asyncio.run(orch._token_renewer.check_and_renew())

    def layers_sync():
        return orch._try_recover_session_from_json()

    def relogin():
        if not _has_loop():
            # 原语在无事件循环时只写日志、不会真正调度——如实报失败而非假成功
            return False
        orch._schedule_auto_relogin()
        return "scheduled"

    return {"token_renew": token_renew, "layers_sync": layers_sync, "relogin": relogin}


def _step_outcome(key: str, raw: Any) -> tuple[str, str]:
    """把自愈原语返回值归一为 (status, detail)——失败原因必须可读"""
    from xianyu_hunter.modules.token_renewer import RenewResult
    if raw is None or raw is False:
        return "failed", _failed_reason(key)
    if raw == "scheduled":
        return "passed", "已在事件循环中调度，结果以会话审计事件为准"
    if isinstance(raw, RenewResult):
        return {
            RenewResult.SUCCESS: ("passed", "token 续期成功"),
            RenewResult.SKIPPED: ("passed", "未到续期窗口，无需动作"),
            RenewResult.FAILED: ("failed", _failed_reason("token_renew")),
            RenewResult.SESSION_EXPIRED: ("failed", "会话已失效，续期无法恢复，需重新登录"),
        }[raw]
    if key == "layers_sync" and raw is True:
        return "passed", "已从 JSON 档案恢复 Cookie 层"
    return "passed", f"{STEP_LABELS[key]}已执行（原语返回 {raw!r}）"


def _run_heal_steps(
    triggered: set[str], healer: dict[str, Callable[[], Any]]
) -> list[dict[str, Any]]:
    """按固定顺序执行命中的自愈步骤，单步异常归一为 failed。"""
    steps: list[dict[str, Any]] = []
    for key in STEP_ORDER:
        if key not in triggered:
            continue
        started = time.monotonic()
        try:
            status, detail = _step_outcome(key, healer[key]())
        except Exception as exc:  # noqa: BLE001 - 失败原因必须可读而非静默
            status, detail = "failed", f"执行异常：{exc}"
        steps.append({
            "step": key, "label": STEP_LABELS[key], "status": status,
            "detail": detail,
            "duration_ms": round((time.monotonic() - started) * 1000, 1),
        })
    return steps


def _skipped_steps(issues: list[dict[str, Any]], heal: bool) -> list[dict[str, Any]]:
    """未执行自愈时，为命中的步骤补 skipped 记录。"""
    reason = "只诊断未自愈（heal=false）" if not heal else "无可自愈问题"
    return [
        {"step": key, "label": STEP_LABELS[key], "status": "skipped",
         "detail": reason, "duration_ms": 0}
        for key in STEP_ORDER
        if any(i.get("step") == key for i in issues)
    ]


def _summarize_report(
    issues: list[dict[str, Any]], steps: list[dict[str, Any]]
) -> dict[str, Any]:
    """统计诊断结论，判断当前是否具备执行条件。"""
    blocked = [i for i in issues if i["severity"] == "critical" and not i["self_healable"]]
    return {
        "issue_count": len(issues),
        "critical": sum(1 for i in issues if i["severity"] == "critical"),
        "self_healable": sum(1 for i in issues if i["self_healable"]),
        "steps_passed": sum(1 for s in steps if s["status"] == "passed"),
        "steps_failed": sum(1 for s in steps if s["status"] == "failed"),
        "can_run": not blocked and not any(s["status"] == "failed" for s in steps),
    }


def run_diagnostics(repo, user_id: str, *, heal: bool = False,
                    healer: dict[str, Callable[[], Any]] | None = None,
                    cookie_dir: str | Path | None = None,
                    layers_provider: Callable[[], list[dict[str, Any]]] | None = None,
                    key_cookies: tuple[str, ...] = DEFAULT_KEY_COOKIES,
                    now: datetime | None = None,
                    audit: bool = True) -> dict[str, Any]:
    """诊断（可选自愈）并产出结构化报告；heal=False 为纯只读诊断。

    不静默重试：每个自愈步骤本次调用至多执行一次，结果与原因都进报告。
    """
    now = now or _now()
    profiles = collect_profiles(
        repo, user_id, cookie_dir=cookie_dir, layers_provider=layers_provider,
        key_cookies=key_cookies, now=now)
    issues = diagnose(profiles, now=now)

    triggered = {i["step"] for i in issues if heal and i.get("self_healable") and i.get("step")}
    if heal and triggered:
        steps = _run_heal_steps(triggered, healer or _default_healer())
    else:
        steps = _skipped_steps(issues, heal)

    report = {
        "version": DIAG_VERSION,
        "user_id": user_id,
        "generated_at": now.isoformat(),
        "heal": heal,
        "profiles": {k: v for k, v in profiles.items() if k != "cookies_source"},
        "issues": issues,
        "steps": steps,
        "summary": _summarize_report(issues, steps),
        "next_steps": [i["next_step"] for i in issues if not i["self_healable"]],
    }
    if audit:
        _audit(repo, report)
    return report


def _failed_reason(key: str) -> str:
    return {
        "token_renew": "token 续期失败：Cookie 层可能已失效，无法仅靠续期恢复",
        "layers_sync": "Cookie 层同步恢复失败：JSON 档案本身不完整",
        "relogin": "自动重登未触发：冷却未到期或自愈次数已达上限",
    }.get(key, "自愈原语返回失败")


def _audit(repo, report: dict[str, Any]) -> None:
    """全过程审计：报告整体落 events（步骤明细、原因、时间都在 payload 内）"""
    try:
        s = report["summary"]
        repo.save_event({
            "type": DIAG_EVENT_TYPE,
            "stage": DIAG_EVENT_STAGE,
            "user_id": report["user_id"],
            "level": "info" if not report["heal"] or s["steps_failed"] == 0 else "warning",
            "message": (
                f"统一诊断（{'自愈' if report['heal'] else '只读'}）："
                f"{s['issue_count']} 项问题，"
                + (f"{s['steps_passed']} 步自愈成功、{s['steps_failed']} 步失败"
                   if report["heal"] else "未执行自愈")
            ),
            "payload": json.dumps(report, ensure_ascii=False, default=str),
        })
    except Exception as exc:  # noqa: BLE001 - 审计失败不吞诊断结果，但要可读告警
        logger.warning("[Diagnostics] 审计事件写入失败: {}", exc)


def _decode_audit_payload(raw: Any) -> dict[str, Any] | None:
    """把事件 payload 规整为 dict；不可解析则返回 None 以跳过该条。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def list_audit_runs(repo, user_id: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
    """自愈审计历史（时间倒序，摘要字段）"""
    try:
        events = repo.list_events_by_type(DIAG_EVENT_TYPE, limit=max(limit * 3, 30))
    except TypeError:
        events = [e for e in repo.list_events(limit=max(limit * 4, 40))
                  if e.get("type") == DIAG_EVENT_TYPE]
    out = []
    for e in events:
        if user_id is not None and str(e.get("user_id") or "") != user_id:
            continue
        payload = _decode_audit_payload(e.get("payload"))
        if payload is None:
            continue
        out.append({
            "generated_at": payload.get("generated_at"),
            "user_id": payload.get("user_id"),
            "heal": payload.get("heal"),
            "summary": payload.get("summary"),
            "steps": [{"step": s["step"], "status": s["status"], "detail": s["detail"]}
                      for s in payload.get("steps", [])],
            "event_created_at": str(e.get("created_at") or ""),
        })
        if len(out) >= limit:
            break
    return out
