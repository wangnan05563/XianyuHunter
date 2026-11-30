"""六阶段任务执行快照：只记录状态，不参与生产流程决策。"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from xianyu_hunter.infra.logger import get_logger

logger = get_logger()

STAGE_DEFINITIONS = (
    ("collect", "采集"),
    ("dedup", "去重"),
    ("evaluate", "评估"),
    ("decide", "决策"),
    ("execute", "执行"),
    ("review", "复盘"),
)


class TaskExecutionTracker:
    """维护并持久化当前一轮的六阶段快照。"""

    def __init__(self, repo: Any, task_id: str) -> None:
        self._repo = repo
        self._task_id = task_id
        self._state: dict[str, Any] | None = None
        self._active_stage: str | None = None
        self._active_started_at = 0.0
        self._failures: dict[str, str] = {}

    @property
    def current_run_id(self) -> str | None:
        """当前轮次 ID；未开始或已重置时为 None。"""
        return str(self._state["run_id"]) if self._state and self._state.get("run_id") else None

    def snapshot(self) -> dict[str, Any] | None:
        """当前轮次六阶段快照的深拷贝（演练 2.0 五步报告取数用，不暴露内部状态）。"""
        return json.loads(json.dumps(self._state, ensure_ascii=False)) if self._state else None

    def reset_run(self) -> None:
        self._state = None
        self._active_stage = None
        self._active_started_at = 0.0
        self._failures = {}

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _new_state(self) -> dict[str, Any]:
        now = self._now_iso()
        return {
            "run_id": uuid.uuid4().hex,
            "status": "running",
            "current_stage": "collect",
            "started_at": now,
            "updated_at": now,
            "finished_at": None,
            "stages": [
                {
                    "key": key,
                    "label": label,
                    "status": "pending",
                    "duration_ms": 0,
                    "failure_reason": None,
                }
                for key, label in STAGE_DEFINITIONS
            ],
        }

    def _stage(self, key: str) -> dict[str, Any]:
        assert self._state is not None
        return next(stage for stage in self._state["stages"] if stage["key"] == key)

    def _close_active(self, status: str, failure_reason: str | None = None) -> None:
        if self._state is None or self._active_stage is None:
            return
        elapsed_ms = int((time.monotonic() - self._active_started_at) * 1000)
        stage = self._stage(self._active_stage)
        stage["duration_ms"] += max(0, elapsed_ms)
        stage["status"] = status
        stage["failure_reason"] = failure_reason or self._failures.get(self._active_stage)
        self._active_stage = None

    def _persist(self) -> None:
        if self._state is None or self._repo is None:
            return
        self._state["updated_at"] = self._now_iso()
        try:
            self._repo.update_task_execution_state(
                self._task_id, json.dumps(self._state, ensure_ascii=False)
            )
        except Exception as exc:  # noqa: BLE001 - 可观测性不得阻断生产任务
            logger.warning("[Task {}] 执行阶段快照写入失败: {}", self._task_id, exc)

    def start_run(self) -> None:
        self.reset_run()
        self._state = self._new_state()
        self.start_stage("collect")

    def start_stage(self, key: str) -> None:
        if self._state is None:
            self.start_run()
            return
        if self._active_stage == key:
            return
        self._close_active("done")
        stage = self._stage(key)
        stage["status"] = "running"
        stage["failure_reason"] = self._failures.get(key)
        self._active_stage = key
        self._active_started_at = time.monotonic()
        self._state["current_stage"] = key
        self._persist()

    def complete_stage(self, key: str) -> None:
        if self._state is None:
            return
        if self._active_stage == key:
            self._close_active("done")
        elif self._stage(key)["status"] == "running":
            self._stage(key)["status"] = "done"
        self._persist()

    def fail_stage(self, key: str, reason: str) -> None:
        if self._state is None:
            return
        self._failures[key] = reason
        if self._active_stage == key:
            self._close_active("failed", reason)
        else:
            stage = self._stage(key)
            stage["status"] = "failed"
            stage["failure_reason"] = reason
        self._state["status"] = "error"
        self._state["current_stage"] = key
        self._persist()

    def fail_current_stage(self, reason: str) -> None:
        if self._state is None:
            return
        key = self._active_stage or self._state["current_stage"] or "collect"
        self.fail_stage(key, reason)

    def finish_run(self, status: str = "completed") -> None:
        if self._state is None:
            return
        self._close_active("done")
        for stage in self._state["stages"]:
            if stage["status"] == "pending":
                stage["status"] = "skipped"
        for key, reason in self._failures.items():
            stage = self._stage(key)
            stage["status"] = "failed"
            stage["failure_reason"] = reason
        self._state["status"] = "error" if self._failures else status
        self._state["finished_at"] = self._now_iso()
        self._persist()
