"""FR-13 执行回放（T06791）：按 trace_id 还原一轮「采集→评估→决策→执行→通知」。

口径：
- trace_id = worker 每轮执行的六阶段快照 run_id（modules/task_execution.py），
  经 ContextVar 自动注入本轮所有事件（infra/repo_events.save_event / upsert_eval_event）。
- 回放持久化复用 events 表（type=task.replay），不新增表结构（与 FR-11 演练报告同模式）。
- 不可篡改：回放内容（除 digest 外全部字段）做规范化 JSON + SHA256 摘要随体存储；
  读取/导出时重算比对，intact=false 即说明落库内容被外部改过。
- 脱敏：证据事件 payload 中命中敏感键名（cookie/token/手机号等）的值遮蔽后再入回放，
  导出的诊断包只含脱敏后内容。
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from datetime import date, datetime, timezone
from typing import Any

from xianyu_hunter.infra.logger import get_logger

logger = get_logger()

REPLAY_VERSION = "fr13-v1"
REPLAY_EVENT_TYPE = "task.replay"
REPLAY_EVENT_STAGE = "replay"

# FR-13 回放步骤骨架：六阶段快照去掉「复盘」，再补派生的「通知」步
STEP_DEFINITIONS: tuple[tuple[str, str], ...] = (
    ("collect", "采集"),
    ("dedup", "去重"),
    ("evaluate", "评估"),
    ("decide", "决策"),
    ("execute", "执行"),
    ("notify", "通知"),
)
_STEP_LABELS = dict(STEP_DEFINITIONS)

# 通知步的事件特征：notifier hub 以 stage=notify 落事件（modules/notifier/hub.py），
# 兼容部分历史链路只写 type=notify.* 的情况
_NOTIFY_STAGES = {"notify"}
_NOTIFY_TYPE_PREFIXES = ("notify.",)

# 脱敏键名片段（与 action_cards._SENSITIVE_KEY_PARTS 同思路，按回放证据面裁剪）
_SENSITIVE_KEY_PARTS = (
    "cookie", "token", "password", "passwd", "secret", "apikey", "api_key",
    "authorization", "m5tk", "session", "phone", "mobile", "idcard", "id_card",
)
_PHONE_RE = re.compile(r"1[3-9]\d{9}")

_STEP_STATUS_MAP = {
    "done": "passed", "failed": "failed", "skipped": "skipped",
    "running": "failed", "pending": "skipped",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 脱敏与摘要
# ---------------------------------------------------------------------------

def _mask_key(key: str) -> bool:
    k = str(key).lower()
    return any(p in k for p in _SENSITIVE_KEY_PARTS)


def sanitize(obj: Any) -> Any:
    """递归遮蔽敏感键值 + 手机号正则脱敏 + 时间值 JSON 化（回放与诊断包导出共用）"""
    if isinstance(obj, dict):
        return {
            k: ("***" if _mask_key(k) else sanitize(v)) for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    if isinstance(obj, str):
        return _PHONE_RE.sub(lambda m: m.group(0)[:3] + "****" + m.group(0)[-4:], obj)
    if isinstance(obj, datetime):
        return obj.isoformat(timespec="seconds")
    if isinstance(obj, date):
        return obj.isoformat()
    return obj


# ============== FR-31 诊断包导出加固（T06799） ==============
# 导出面比页面展示面更宽（zip 可离线扩散），因此默认脱敏必须更严：
# 1) 字符串值过全站 PII/凭据/地址规则（sanitize 只做键名遮蔽+手机号）；
# 2) 聊天正文（IM 消息内容）默认整体剔除——NFR-07 明确"不导出聊天正文"，
#    仅保留事件骨架（时间/类型/stage），正文替换为占位符。
_CHAT_STAGE_KEYS = {"stage", "type"}
_CHAT_TYPE_PREFIXES = ("im.", "chat.", "message.", "notify.im")
_CHAT_BODY_FIELDS = ("content", "body", "text", "message", "msg", "chat_log")
_CHAT_OMIT_MARK = "***聊天正文未导出（NFR-07 默认脱敏）***"


def sanitize_export(obj: Any) -> Any:
    """导出级脱敏：键名遮蔽 + 值级 PII/凭据/地址全规则 + 时间值 JSON 化。"""
    from xianyu_hunter.modules.trust_text import sanitize_pii
    if isinstance(obj, dict):
        return {
            k: ("***" if _mask_key(k) else sanitize_export(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [sanitize_export(v) for v in obj]
    if isinstance(obj, str):
        return sanitize_pii(obj)
    if isinstance(obj, datetime):
        return obj.isoformat(timespec="seconds")
    if isinstance(obj, date):
        return obj.isoformat()
    return obj


def _is_chat_event(event: dict) -> bool:
    etype = str(event.get("type") or "").casefold()
    stage = str(event.get("stage") or "").casefold()
    return (
        etype.startswith(_CHAT_TYPE_PREFIXES)
        or stage in ("im", "chat")
        or "chat" in stage
    )


def _scrub_event_bodies(event: dict) -> bool:
    """就地清理单个事件的正文/导出字段；返回是否命中需剔除的聊天正文。"""
    targets = [event]
    payload = event.get("payload")
    if isinstance(payload, dict):
        targets.append(payload)
    hit = False
    chat = _is_chat_event(event)
    for target in targets:
        for field in _CHAT_BODY_FIELDS:
            if not isinstance(target.get(field), str):
                continue
            if chat:
                if target[field]:
                    target[field] = _CHAT_OMIT_MARK
                    hit = True
            else:
                target[field] = sanitize_export(target[field])
    return hit


def strip_chat_bodies(replay: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """剔除证据事件里的聊天正文（不改原对象），返回 (新 replay, 剔除条数)。"""
    import copy
    out = copy.deepcopy(replay)
    omitted = 0
    for event in ((out.get("evidence") or {}).get("events") or []):
        if isinstance(event, dict) and _scrub_event_bodies(event):
            omitted += 1
    return out, omitted


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest_of(replay: dict[str, Any]) -> str:
    """对除 digest 外的全部字段计算 SHA256（键序规范化，跨进程可复算）"""
    signable = {k: v for k, v in replay.items() if k != "digest"}
    return hashlib.sha256(canonical_json(signable).encode("utf-8")).hexdigest()


def verify_digest(replay: dict[str, Any]) -> bool:
    stored = replay.get("digest")
    return bool(stored) and hmac_equal(stored, digest_of(replay))


def hmac_equal(a: str, b: str) -> bool:
    """常量时间比较，避免摘要校验被计时探测"""
    return hashlib.sha256(str(a).encode()).digest() == hashlib.sha256(str(b).encode()).digest()


# ---------------------------------------------------------------------------
# 回放构建
# ---------------------------------------------------------------------------

def _event_payload(event: dict[str, Any]) -> dict[str, Any]:
    payload = event.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            payload = {"raw": payload}
    return payload if isinstance(payload, dict) else {}


def _is_notify_event(event: dict[str, Any]) -> bool:
    stage = str(event.get("stage") or "")
    etype = str(event.get("type") or "")
    return stage in _NOTIFY_STAGES or etype.startswith(_NOTIFY_TYPE_PREFIXES)


def _steps_from_snapshot(snapshot: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    stages = {s.get("key"): s for s in (snapshot or {}).get("stages", [])}
    steps: dict[str, dict[str, Any]] = {}
    for key, label in STEP_DEFINITIONS:
        if key == "notify":
            continue
        stage = stages.get(key)
        if stage is None:
            steps[key] = {
                "key": key, "label": label, "status": "skipped",
                "duration_ms": 0, "error_code": None, "operator": None, "event_ids": [],
            }
            continue
        steps[key] = {
            "key": key, "label": label,
            "status": _STEP_STATUS_MAP.get(str(stage.get("status")), "failed"),
            "duration_ms": int(stage.get("duration_ms") or 0),
            "error_code": stage.get("failure_reason"),
            "operator": None, "event_ids": [],
        }
    return steps


def _step_key_for_event(event: dict[str, Any]) -> str | None:
    """把事件映射到回放步骤：优先 stage，其次 type 前缀"""
    stage = str(event.get("stage") or "")
    etype = str(event.get("type") or "")
    if _is_notify_event(event):
        return "notify"
    mapping = {
        "search": "collect", "collect": "collect", "dedup": "dedup",
        "evaluate": "evaluate", "eval": "evaluate", "decide": "decide",
        "execute": "execute", "buy": "execute",
    }
    if stage in mapping:
        return mapping[stage]
    if etype.startswith("eval."):
        return "evaluate"
    if etype.startswith(("task.search_done", "item.discovered", "item.found")):
        return "collect"
    if etype.startswith(("task.buy", "buy.")):
        return "execute"
    return None


def _operator_of(events: list[dict[str, Any]]) -> str:
    operators = {str(e.get("user_id")) for e in events if e.get("user_id")}
    if not operators:
        return "system"
    if operators == {"default"}:
        return "system(default)"
    return "user:" + ",".join(sorted(operators))


def _load_snapshot(task: dict[str, Any]) -> dict[str, Any] | None:
    raw_state = task.get("execution_state")
    if isinstance(raw_state, str) and raw_state:
        try:
            parsed = json.loads(raw_state)
        except ValueError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return raw_state if isinstance(raw_state, dict) else None


def _collect_trace_events(repo: Any, trace: str | None, user_id: str | None) -> list[dict[str, Any]]:
    if not (trace and hasattr(repo, "list_events_by_trace")):
        return []
    return [
        e for e in repo.list_events_by_trace(trace, user_id=user_id)
        if e.get("type") != REPLAY_EVENT_TYPE
    ]


def _fold_events_into_steps(
    steps: dict[str, dict[str, Any]], events: list[dict[str, Any]],
) -> None:
    """把事件按阶段归入步骤并补齐事件证据；error 事件可将步骤抬为 failed。"""
    for event in events:
        key = _step_key_for_event(event)
        if key is None:
            continue
        step = steps.setdefault(key, {
            "key": key, "label": _STEP_LABELS.get(key, key), "status": "skipped",
            "duration_ms": 0, "error_code": None, "operator": None, "event_ids": [],
        })
        step["event_ids"].append(event.get("id"))
        if event.get("level") == "error" and step["status"] != "failed":
            # 快照没标失败但链路里有 error 事件：状态以证据为准
            step["status"] = "failed"
            step["error_code"] = step["error_code"] or event.get("message")


def _ensure_notify_step(
    steps: dict[str, dict[str, Any]], notify_events: list[dict[str, Any]],
) -> None:
    if "notify" not in steps:
        steps["notify"] = {
            "key": "notify", "label": "通知",
            "status": "passed" if notify_events else "skipped",
            "duration_ms": 0,
            "error_code": next(
                (e.get("message") for e in notify_events if e.get("level") == "error"), None
            ),
            "operator": None, "event_ids": [e.get("id") for e in notify_events],
        }
        return
    if not notify_events:
        return
    step = steps["notify"]
    err = next((e.get("message") for e in notify_events if e.get("level") == "error"), None)
    if err:
        step["status"] = "failed"
        step["error_code"] = step["error_code"] or err
    elif step["status"] == "skipped":
        step["status"] = "passed"


def _evidence_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": e.get("id"),
            "type": e.get("type"),
            "stage": e.get("stage"),
            "level": e.get("level"),
            "message": e.get("message"),
            "created_at": str(e.get("created_at") or ""),
            "payload": sanitize(_event_payload(e)),
        }
        for e in events
    ]


def _replay_orders(
    repo: Any, task_id: str, user_id: str | None, snapshot: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    if not hasattr(repo, "list_orders"):
        return []
    window_start = _coerce_dt((snapshot or {}).get("started_at"))
    orders: list[dict[str, Any]] = []
    for order in repo.list_orders(task_id=task_id, user_id=user_id, limit=200):
        created_at = _coerce_dt(order.get("created_at"))
        if window_start and (not created_at or created_at < window_start):
            continue
        orders.append(sanitize({k: v for k, v in order.items() if k not in ("raw",)}))
    return orders


def build_replay(
    repo: Any,
    *,
    task_id: str,
    trace_id: str | None = None,
    run_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """构建一轮执行的回放。trace_id 缺省时取任务最新快照的 run_id。

    返回 None 表示任务不存在；无链路数据时返回 steps 全 skipped 的空回放
    （让入口页能给出「本轮无可回放事件」而不是 404 黑洞）。
    """
    task = repo.get_task(task_id, user_id) if user_id is not None else repo.get_task(task_id)
    if task is None:
        return None
    snapshot = _load_snapshot(task)
    trace = trace_id or run_id or (snapshot or {}).get("run_id")
    events = _collect_trace_events(repo, trace, user_id)

    steps = _steps_from_snapshot(snapshot)
    _fold_events_into_steps(steps, events)
    _ensure_notify_step(steps, [e for e in events if _is_notify_event(e)])
    ordered = [steps[k] for k, _ in STEP_DEFINITIONS if k in steps]
    for step in ordered:
        step["operator"] = _operator_of(
            [e for e in events if e.get("id") in step["event_ids"]] or events[:1]
        )

    orders = _replay_orders(repo, task_id, user_id, snapshot)
    replay: dict[str, Any] = {
        "version": REPLAY_VERSION,
        "trace_id": trace,
        "task_id": task_id,
        "run_id": (snapshot or {}).get("run_id"),
        "generated_at": now_iso(),
        "run_status": (snapshot or {}).get("status"),
        "started_at": (snapshot or {}).get("started_at"),
        "finished_at": (snapshot or {}).get("finished_at"),
        "steps": ordered,
        "evidence": {"events": _evidence_events(events), "orders": orders},
        "summary": {
            "event_count": len(events),
            "failed_steps": [s["key"] for s in ordered if s["status"] == "failed"],
        },
    }
    replay["digest"] = digest_of(replay)
    return replay


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _coerce_dt(value: Any) -> datetime | None:
    """把 datetime / ISO 字符串统一成可比较的 UTC 时间（naive 视为 UTC）。"""
    if isinstance(value, datetime):
        dt = value
    elif value:
        dt = _parse_iso(str(value))
    else:
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# 持久化与读取
# ---------------------------------------------------------------------------

def save_replay(repo: Any, replay: dict[str, Any]) -> None:
    """回放写入 events 表（事件行显式带 trace_id，失败仅告警不阻断）"""
    try:
        failed = replay["summary"]["failed_steps"]
        repo.save_event({
            "type": REPLAY_EVENT_TYPE,
            "stage": REPLAY_EVENT_STAGE,
            "task_id": replay.get("task_id"),
            "trace_id": replay.get("trace_id"),
            "level": "warning" if failed else "info",
            "message": (
                f"执行回放 {str(replay.get('trace_id') or '')[:8]}："
                + (f"{len(failed)} 步失败（{'、'.join(failed)}）" if failed else "全链路通过")
            ),
            "payload": json.dumps(replay, ensure_ascii=False),
        })
    except Exception as exc:  # noqa: BLE001 - 可观测性写入不得影响主流程
        logger.warning("[Replay] 回放写入失败: {}", exc)


def load_replay_by_trace(
    repo: Any, trace_id: str, user_id: str | None = None
) -> dict[str, Any] | None:
    """取该链路最近一次回放（同一 trace 可重复生成，取最新）"""
    if not trace_id or not hasattr(repo, "list_events_by_trace"):
        return None
    for event in reversed(repo.list_events_by_trace(trace_id, user_id=user_id)):
        if event.get("type") != REPLAY_EVENT_TYPE:
            continue
        payload = _event_payload(event)
        if payload.get("digest"):
            return payload
    return None


def list_replays(
    repo: Any, task_id: str, limit: int = 10, user_id: str | None = None
) -> list[dict[str, Any]]:
    """任务维度的回放历史（事件按时间倒序，附 intact 校验结果）"""
    events = repo.list_events(task_id=task_id, limit=max(limit * 4, 40), user_id=user_id) \
        if hasattr(repo, "list_events") else []
    out: list[dict[str, Any]] = []
    for event in events:
        if event.get("type") != REPLAY_EVENT_TYPE:
            continue
        payload = _event_payload(event)
        if not payload.get("digest"):
            continue
        out.append({
            "trace_id": payload.get("trace_id"),
            "generated_at": payload.get("generated_at"),
            "run_status": payload.get("run_status"),
            "failed_steps": (payload.get("summary") or {}).get("failed_steps") or [],
            "intact": verify_digest(payload),
        })
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------------------
# 导出：markdown 摘要 + 脱敏诊断包
# ---------------------------------------------------------------------------

def render_markdown(replay: dict[str, Any]) -> str:
    lines = [
        f"# 执行回放 {replay.get('trace_id')}",
        "",
        f"- 任务：{replay.get('task_id')}｜轮次：{replay.get('run_id') or '-'}",
        f"- 链路状态：{replay.get('run_status') or '-'}"
        f"｜开始 {replay.get('started_at') or '-'}｜结束 {replay.get('finished_at') or '-'}",
        f"- 生成时间：{replay.get('generated_at')}",
        f"- 完整性摘要（SHA256）：`{replay.get('digest')}`",
        "",
        "| 步骤 | 状态 | 耗时 | 错误码/原因 | 操作者 | 关联事件 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for step in replay.get("steps", []):
        dur = step.get("duration_ms")
        lines.append(
            f"| {step.get('label')} | {step.get('status')} | "
            f"{(f'{dur}ms' if isinstance(dur, (int, float)) else '-')} | "
            f"{step.get('error_code') or '-'} | {step.get('operator') or '-'} | "
            f"{len(step.get('event_ids') or [])} |"
        )
    evidence = replay.get("evidence") or {}
    lines += ["", f"## 证据事件（已脱敏，共 {len(evidence.get('events') or [])} 条）", ""]
    for event in (evidence.get("events") or [])[:80]:
        lines.append(
            f"- `{event.get('created_at')}` [{event.get('level')}] "
            f"{event.get('type')}（{event.get('stage')}）：{event.get('message')}"
        )
    return "\n".join(lines) + "\n"


def bundle_preview(replay: dict[str, Any]) -> dict[str, Any]:
    """导出前预览（FR-31）：不落 zip，返回文件清单与脱敏统计供用户确认。"""
    hardened, omitted = strip_chat_bodies(replay)
    safe = sanitize_export(hardened)
    files = {
        "replay.json": json.dumps(safe, ensure_ascii=False, indent=2),
        "replay.md": render_markdown(safe),
    }
    return {
        "trace_id": replay.get("trace_id"),
        "intact": verify_digest(replay),
        "files": [
            {
                "name": name,
                "size_bytes": len(content.encode("utf-8")),
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            }
            for name, content in files.items()
        ],
        "privacy": {
            "chat_bodies_omitted": omitted,
            "cookies_address_chat_exported": False,
            "value_level_pii_masking": True,
            "note": "导出包默认剔除聊天正文，值级脱敏覆盖凭据/手机号/邮箱/身份证/地址",
        },
    }


def build_bundle(replay: dict[str, Any]) -> bytes:
    """脱敏诊断包 zip：replay.json + replay.md + manifest.json（各文件 SHA256 + 回放摘要）

    FR-31：导出前再过一遍值级脱敏（sanitize_export）并剔除聊天正文；
    事件级 sanitize 在 load_replay 已做，这里叠加更严的导出面规则。
    """
    hardened, chat_omitted = strip_chat_bodies(replay)
    replay_for_export = sanitize_export(hardened)
    replay_json = json.dumps(replay_for_export, ensure_ascii=False, indent=2)
    replay_md = render_markdown(replay_for_export)
    files = {
        "replay.json": replay_json,
        "replay.md": replay_md,
    }
    manifest = {
        "version": REPLAY_VERSION,
        "trace_id": replay.get("trace_id"),
        "task_id": replay.get("task_id"),
        "replay_digest": replay.get("digest"),
        "intact": verify_digest(replay),
        "packaged_at": now_iso(),
        "privacy": {
            "chat_bodies_omitted": chat_omitted,
            "cookies_address_chat_exported": False,
        },
        "files": {
            name: hashlib.sha256(content.encode("utf-8")).hexdigest()
            for name, content in files.items()
        },
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content)
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    return buf.getvalue()
