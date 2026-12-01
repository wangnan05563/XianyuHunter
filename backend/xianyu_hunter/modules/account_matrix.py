"""FR-15 账号矩阵（T06792）：每个登录账号的健康与状态一屏聚合。

口径：
- 账号主体是 users 表（多用户登录态），与 /api/auth/accounts 同源；
  在线状态即 users.status（active/expired/disabled，由 probe_all_accounts 状态机维护）。
- 全部维度为只读派生，不新增表、不写状态：Cookie 年龄来自 user_cookies 行，
  最近成功来自 events 成功类型行，绑定任务来自 tasks.user_id，
  代理来自全局 proxies 池摘要（账号级无绑定，池状态对每行同见）。
- 健康分 0-100 由四个维度加权（state 30 / cookie 30 / freshness 20 / risk 20），
  每个维度附带扣分原因（reasons），前端可展开对照；与 session_health.py
  （需要浏览器实时探测）互补：本模块回答"这号能不能跑"，不做主动探测。
- 用户隔离：逐账号独立聚合，任一账号的失败/过期/禁用不影响其他账号行。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import text as sa_text

# 成功事件口径：一轮执行"最近成功"的证据类型
_SUCCESS_EVENT_TYPES = ("buy.succeeded", "task.search_done", "eval.passed")

# Cookie 年龄阈值（天）：超过即标记老化（与 token 续期节奏对齐的展示口径）
COOKIE_STALE_DAYS = 30
# 无成功记录判定的观察窗（天）
_NO_SUCCESS_WINDOW_DAYS = 7

# 健康分维度权重（总和 100）
WEIGHTS = {"state": 30, "cookie": 30, "freshness": 20, "risk": 20}
# 每个风险标签的扣分（risk 维度内）
RISK_TAG_PENALTY = 7


def _now() -> datetime:
    # 与 _utcnow() 落库口径一致：naive UTC，避免 aware/naive 比较 TypeError
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _utc_ts(now: datetime) -> float:
    # naive UTC datetime 的 .timestamp() 会按本地时区解释，必须显式标注 UTC
    return now.replace(tzinfo=timezone.utc).timestamp()


def _as_naive(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if isinstance(value, datetime) and value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value if isinstance(value, datetime) else None


def _age_days(value: Any, now: datetime) -> float | None:
    dt = _as_naive(value)
    return (now - dt).total_seconds() / 86400.0 if dt else None


def _iso(value: Any) -> str | None:
    dt = _as_naive(value)
    return dt.isoformat() if dt else None


def _cookie_block(conn, user_id: str, now: datetime) -> dict[str, Any]:
    rows = conn.execute(sa_text(
        "SELECT created_at, updated_at, expires FROM user_cookies WHERE user_id=:uid"
    ), {"uid": user_id}).fetchall()
    if not rows:
        return {"count": 0, "age_days": None, "expired_count": 0, "oldest_updated_at": None}
    oldest_created = min(_as_naive(r[0]) or now for r in rows)
    latest_updated = max(_as_naive(r[1]) or oldest_created for r in rows)
    expired = sum(1 for r in rows if (r[2] or -1) > 0 and r[2] < _utc_ts(now))
    return {
        "count": len(rows),
        # Cookie 年龄取最近一次刷新（updated 最大）距今：刚续期即年龄小
        "age_days": round((now - latest_updated).total_seconds() / 86400.0, 2),
        "expired_count": expired,
        "first_created_at": _iso(oldest_created),
        "latest_updated_at": _iso(latest_updated),
    }


def _last_success(conn, user_id: str) -> datetime | None:
    placeholders = ", ".join(f":t{i}" for i in range(len(_SUCCESS_EVENT_TYPES)))
    params: dict[str, Any] = {"uid": user_id}
    params.update({f"t{i}": t for i, t in enumerate(_SUCCESS_EVENT_TYPES)})
    row = conn.execute(sa_text(
        f"SELECT MAX(created_at) FROM events WHERE user_id=:uid AND level!='error' "
        f"AND type IN ({placeholders})"
    ), params).fetchone()
    return _as_naive(row[0]) if row and row[0] else None


def _bound_tasks(conn, user_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(sa_text(
        "SELECT id, name, status FROM tasks WHERE user_id=:uid ORDER BY created_at"
    ), {"uid": user_id}).fetchall()
    return [{"id": r[0], "name": r[1], "status": r[2]} for r in rows]


def _proxy_summary(conn) -> dict[str, Any]:
    rows = conn.execute(sa_text("SELECT status FROM proxies")).fetchall()
    total = len(rows)
    active = sum(1 for r in rows if r[0] == "active")
    return {
        "total": total,
        "active": active,
        "disabled": total - active,
        "note": "全局轮换池，账号级无独占绑定" if total else "未配置代理（直连）",
    }


def _recent_risk_event_types(conn, user_id: str, now: datetime) -> set[str]:
    since = now - timedelta(days=_NO_SUCCESS_WINDOW_DAYS)
    rows = conn.execute(sa_text(
        "SELECT DISTINCT type FROM events WHERE user_id=:uid AND created_at>=:since "
        "AND type IN ('login.expired','waf.blocked','auth.cookie_self_heal')"
    ), {"uid": user_id, "since": since}).fetchall()
    return {r[0] for r in rows}


def _risk_tags(user: dict[str, Any], cookie: dict[str, Any],
               last_success: datetime | None, proxy: dict[str, Any],
               risky_events: set[str], now: datetime) -> list[str]:
    tags: list[str] = []
    if user["status"] == "disabled":
        tags.append("已禁用")
    elif user["status"] == "expired":
        tags.append("登录过期")
    if cookie["count"] == 0:
        tags.append("无登录态Cookie")
    else:
        if cookie["expired_count"] > 0:
            tags.append("Cookie已过期")
        if (cookie["age_days"] or 0) > COOKIE_STALE_DAYS:
            tags.append("Cookie老化")
    if "login.expired" in risky_events:
        tags.append("近期登录过期")
    if "waf.blocked" in risky_events:
        tags.append("近期风控拦截")
    days_since_success = _age_days(last_success, now)
    if last_success is None or days_since_success > _NO_SUCCESS_WINDOW_DAYS:
        tags.append(f"{_NO_SUCCESS_WINDOW_DAYS}天无成功记录")
    if proxy["total"] > 0 and proxy["active"] == 0:
        tags.append("代理池不可用")
    return tags


def _health(user: dict[str, Any], cookie: dict[str, Any],
            last_success: datetime | None, tags: list[str],
            now: datetime) -> dict[str, Any]:
    reasons: list[dict[str, Any]] = []

    if user["status"] == "active":
        state_score, state_detail = WEIGHTS["state"], "账号状态正常"
    elif user["status"] == "expired":
        state_score, state_detail = 10, "登录已过期，需重新登录"
    else:
        state_score, state_detail = 0, "账号已禁用"
    reasons.append({"key": "state", "label": "账号状态",
                    "score": state_score, "max": WEIGHTS["state"], "detail": state_detail})

    if cookie["count"] == 0:
        cookie_score, cookie_detail = 0, "无 Cookie 记录"
    elif cookie["expired_count"] > 0:
        cookie_score = max(10, WEIGHTS["cookie"] // 2)
        cookie_detail = f"{cookie['expired_count']} 条 Cookie 已过期"
    elif (cookie["age_days"] or 0) > COOKIE_STALE_DAYS:
        cookie_score = WEIGHTS["cookie"] - 5
        cookie_detail = f"Cookie 已 {round(cookie['age_days'])} 天未刷新（阈值 {COOKIE_STALE_DAYS} 天）"
    else:
        cookie_score = WEIGHTS["cookie"]
        cookie_detail = f"{cookie['count']} 条 Cookie 均在有效期内"
    reasons.append({"key": "cookie", "label": "Cookie 健康",
                    "score": cookie_score, "max": WEIGHTS["cookie"], "detail": cookie_detail})

    days = _age_days(last_success, now)
    if days is None:
        fresh_score, fresh_detail = 0, "无成功执行记录"
    elif days <= 1:
        fresh_score, fresh_detail = WEIGHTS["freshness"], "24 小时内有成功执行"
    elif days <= 7:
        fresh_score, fresh_detail = 14, f"{round(days, 1)} 天前最近成功"
    elif days <= 30:
        fresh_score, fresh_detail = 7, f"{round(days)} 天前最近成功，活跃度低"
    else:
        fresh_score, fresh_detail = 0, "超过 30 天无成功执行"
    reasons.append({"key": "freshness", "label": "活跃与成功",
                    "score": fresh_score, "max": WEIGHTS["freshness"], "detail": fresh_detail})

    risk_score = max(0, WEIGHTS["risk"] - RISK_TAG_PENALTY * len(tags))
    risk_detail = "、".join(tags) if tags else "无风险标签"
    reasons.append({"key": "risk", "label": "风险标签",
                    "score": risk_score, "max": WEIGHTS["risk"], "detail": risk_detail})

    return {"score": sum(r["score"] for r in reasons), "reasons": reasons}


def build_matrix(engine, users: list[dict[str, Any]], *, current_user_id: str | None = None,
                 now: datetime | None = None) -> dict[str, Any]:
    """按 users 列表逐账号聚合矩阵行；now 可注入以便测试。"""
    now = now or _now()
    with engine.connect() as conn:
        proxy = _proxy_summary(conn)
        rows: list[dict[str, Any]] = []
        for u in users:
            uid = u.get("user_id", "")
            cookie = _cookie_block(conn, uid, now)
            last_success = _last_success(conn, uid)
            tasks = _bound_tasks(conn, uid)
            risky = _recent_risk_event_types(conn, uid, now)
            user = {"user_id": uid, "status": u.get("status", "active")}
            tags = _risk_tags(user, cookie, last_success, proxy, risky, now)
            health = _health(user, cookie, last_success, tags, now)
            rows.append({
                "user_id": uid,
                "nickname": u.get("nickname", ""),
                "custom_alias": u.get("custom_alias", ""),
                "status": user["status"],
                "online": user["status"] == "active",
                "is_current": uid == current_user_id,
                "last_active_at": _iso(u.get("last_active_at")),
                "last_login_at": _iso(u.get("last_login_at")),
                "cookie": cookie,
                "last_success_at": _iso(last_success),
                "bound_tasks": tasks,
                "proxy": proxy,
                "risk_tags": tags,
                "health": health,
            })
    rows.sort(key=lambda r: (-int(r["is_current"]), r["health"]["score"]))
    summary = {
        "total": len(rows),
        "online": sum(1 for r in rows if r["online"]),
        "expired": sum(1 for r in rows if r["status"] == "expired"),
        "disabled": sum(1 for r in rows if r["status"] == "disabled"),
        "runnable": sum(1 for r in rows if r["health"]["score"] >= 60),
    }
    return {"accounts": rows, "summary": summary, "generated_at": now.isoformat()}
