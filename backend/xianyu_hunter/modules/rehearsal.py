"""演练 2.0（FR-11）：五步报告的构建、持久化与诊断包导出。

口径（三期 PRD FR-11）：任务级/商品级演练均走完整浏览器链路到订单确认页，
确认支付前硬中止；输出「采集→去重→评估→决策→执行」五步报告，
每步含状态、耗时与失败原因，报告含脱敏截图，可导出诊断包。
全程不产生真实订单、不占单日额度、不触发交易。

报告持久化复用 events 表（type=dry_run_report），不新增表结构；
截图落盘 get_data_dir()/rehearsal/<report_id>/，诊断包按 report_id 打包。
"""
from __future__ import annotations

import io
import json
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from xianyu_hunter.infra.logger import get_logger
from xianyu_hunter.paths import get_data_dir

logger = get_logger()

REPORT_EVENT_TYPE = "dry_run_report"
REPORT_EVENT_STAGE = "dry_run_report"

# 五步报告骨架（六阶段执行快照去掉「复盘」即为演练五步）
STEP_KEYS: tuple[str, ...] = ("collect", "dedup", "evaluate", "decide", "execute")
STEP_LABELS: dict[str, str] = {
    "collect": "采集",
    "dedup": "去重",
    "evaluate": "评估",
    "decide": "决策",
    "execute": "执行（硬中止）",
}
# 执行快照状态 → 报告步骤状态
_SNAPSHOT_STATUS_MAP = {"done": "passed", "failed": "failed", "skipped": "skipped",
                        "running": "failed", "pending": "skipped"}


def new_report_id() -> str:
    return uuid.uuid4().hex


def artifact_dir(report_id: str) -> Path:
    """报告截图/诊断附件的落盘目录（按需创建）。"""
    path = get_data_dir() / "rehearsal" / report_id
    path.mkdir(parents=True, exist_ok=True)
    return path


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_step(
    key: str,
    status: str,
    *,
    duration_ms: int | None = None,
    detail: str = "",
    fail_reason: str | None = None,
    screenshot: str | None = None,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": STEP_LABELS.get(key, key),
        "status": status,
        "duration_ms": duration_ms,
        "detail": detail,
        "fail_reason": fail_reason,
        "screenshot": screenshot,
    }


def steps_from_snapshot(snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    """把六阶段执行快照的五个演练相关步骤转成报告步骤（含耗时与失败原因）。"""
    stages = {s.get("key"): s for s in (snapshot or {}).get("stages", [])}
    steps: list[dict[str, Any]] = []
    for key in STEP_KEYS:
        stage = stages.get(key)
        if stage is None:
            steps.append(make_step(key, "skipped", detail="本轮未到达该阶段"))
            continue
        steps.append(make_step(
            key,
            _SNAPSHOT_STATUS_MAP.get(str(stage.get("status")), "failed"),
            duration_ms=int(stage.get("duration_ms") or 0),
            fail_reason=stage.get("failure_reason"),
        ))
    return steps


def enrich_execute_step(
    steps: list[dict[str, Any]],
    *,
    dry_run_timings: dict[str, Any] | None = None,
    stopped: bool = False,
    fail_reason: str | None = None,
) -> None:
    """用 Buyer 链路耗时补齐「执行」步：navigate/click/wait 各段 + 脱敏截图。"""
    execute = next((s for s in steps if s["key"] == "execute"), None)
    if execute is None:
        return
    timings = dry_run_timings or {}
    if timings.get("total_sec") is not None:
        execute["duration_ms"] = int(float(timings["total_sec"]) * 1000)
    execute["screenshot"] = timings.get("screenshot") or None
    chain = {k: v for k, v in timings.items() if k.endswith("_sec")}
    if stopped:
        execute["status"] = "passed"
        execute["detail"] = (
            "已到达订单确认页，提交订单前硬中止（未产生真实订单）"
            + (f"；链路分段耗时 {json.dumps(chain, ensure_ascii=False)}" if chain else "")
        )
    elif fail_reason:
        execute["status"] = "failed"
        execute["fail_reason"] = fail_reason
        if chain:
            execute["detail"] = f"链路分段耗时 {json.dumps(chain, ensure_ascii=False)}"


def build_report(
    *,
    report_id: str,
    scope: str,
    task_id: str | None,
    item_id: str | None,
    steps: list[dict[str, Any]],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "report_id": report_id,
        "scope": scope,  # task | item
        "task_id": task_id,
        "item_id": item_id,
        "generated_at": now_iso(),
        "hard_stop_point": "订单确认页（提交订单动作之前）",
        "guarantees": ["不产生真实订单", "不占单日额度", "不触发交易"],
        "steps": steps,
        "extra": extra or {},
    }


def report_is_ok(report: dict[str, Any]) -> bool:
    return bool(report.get("steps")) and all(
        s.get("status") in ("passed", "skipped") for s in report["steps"]
    )


def save_report(repo: Any, report: dict[str, Any]) -> None:
    """报告写入 events 表（失败仅告警，不阻断演练主流程）。"""
    try:
        summary = "通过" if report_is_ok(report) else "存在失败步骤"
        repo.save_event({
            "type": REPORT_EVENT_TYPE,
            "task_id": report.get("task_id") or "",
            "stage": REPORT_EVENT_STAGE,
            "level": "info" if report_is_ok(report) else "warning",
            "message": (
                f"演练 2.0 报告 {report['report_id'][:8]}（{report.get('scope')}）：{summary}"
            ),
            "payload": json.dumps(report, ensure_ascii=False),
        })
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Rehearsal] 报告写入失败: {}", exc)


def _event_to_report(event: dict[str, Any]) -> dict[str, Any] | None:
    payload = event.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except (TypeError, ValueError):
            return None
    if isinstance(payload, dict) and payload.get("report_id"):
        return payload
    return None


def list_reports(repo: Any, *, limit: int = 20, task_id: str | None = None) -> list[dict[str, Any]]:
    events = repo.list_events_by_type(REPORT_EVENT_TYPE, task_id=task_id, limit=max(limit * 2, limit))
    reports = [r for r in (_event_to_report(e) for e in events) if r]
    return reports[:limit]


def load_report(repo: Any, report_id: str) -> dict[str, Any] | None:
    for event in repo.list_events_by_type(REPORT_EVENT_TYPE, limit=200):
        report = _event_to_report(event)
        if report and report.get("report_id") == report_id:
            return report
    return None


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# 演练 2.0 报告 {report['report_id']}",
        "",
        f"- 范围：{'任务级' if report.get('scope') == 'task' else '商品级'}"
        f"（task={report.get('task_id') or '-'}，item={report.get('item_id') or '-'}）",
        f"- 生成时间：{report.get('generated_at')}",
        f"- 硬中止点：{report.get('hard_stop_point')}",
        f"- 安全保证：{'、'.join(report.get('guarantees', []))}",
        "",
        "| 步骤 | 状态 | 耗时 | 说明 | 失败原因 | 脱敏截图 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for step in report.get("steps", []):
        dur = step.get("duration_ms")
        lines.append(
            f"| {step.get('label')} | {step.get('status')} | "
            f"{(f'{dur / 1000:.2f}s' if isinstance(dur, (int, float)) else '-')} | "
            f"{step.get('detail') or '-'} | {step.get('fail_reason') or '-'} | "
            f"{step.get('screenshot') or '-'} |"
        )
    return "\n".join(lines) + "\n"


def build_bundle(report: dict[str, Any]) -> bytes:
    """诊断包：report.json + report.md + 脱敏截图（zip，内存构建）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("report.json", json.dumps(report, ensure_ascii=False, indent=2))
        zf.writestr("report.md", render_markdown(report))
        manifest: list[str] = []
        shot_dir = get_data_dir() / "rehearsal" / str(report.get("report_id"))
        if shot_dir.is_dir():
            for file in sorted(shot_dir.iterdir()):
                if file.is_file() and file.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    zf.write(file, arcname=f"screenshots/{file.name}")
                    manifest.append(file.name)
        zf.writestr("manifest.json", json.dumps({
            "report_id": report.get("report_id"),
            "screenshots": manifest,
            "packaged_at": now_iso(),
            "elapsed_build_ms": 0,
        }, ensure_ascii=False))
    return buf.getvalue()
