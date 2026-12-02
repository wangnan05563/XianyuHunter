"""T06888：execution_state 租约的并发接管与终态释放。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.task_execution import TaskExecutionTracker


@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    repository = Repository(str(tmp_path / "lease.db"))
    repository.upsert_task({"id": "t1", "name": "任务", "keyword": "iPhone", "mode": "notify"})
    yield repository
    repository.engine.dispose()


def _state(repo: Repository) -> dict:
    return repo.get_task("t1")["execution_state"]


def test_run_records_lease_owner_and_expiry(repo: Repository) -> None:
    tracker = TaskExecutionTracker(repo, "t1", lease_seconds=120)
    tracker.start_run()

    state = _state(repo)
    assert state["lease_id"] == tracker.lease_id
    assert state["lease_owner"]
    assert state["heartbeat_at"]
    assert state["lease_expires_at"]
    expires = datetime.fromisoformat(state["lease_expires_at"])
    heartbeat = datetime.fromisoformat(state["heartbeat_at"])
    assert (expires - heartbeat).total_seconds() == pytest.approx(120, abs=2)


def test_stale_executor_cannot_overwrite_new_run(repo: Repository) -> None:
    old = TaskExecutionTracker(repo, "t1", lease_id="old-lease")
    old.start_run()

    new = TaskExecutionTracker(repo, "t1", lease_id="new-lease")
    new.start_run()
    new.start_stage("dedup")

    old.start_stage("dedup")  # 旧执行者迟到写入
    old.complete_stage("dedup")

    state = _state(repo)
    assert state["lease_id"] == "new-lease"
    assert state["current_stage"] == "dedup"
    assert old.is_lease_expired() is False  # 本地状态仍在租期内，只是写入被拒绝


def test_repository_conditional_writer_is_atomic(repo: Repository) -> None:
    repo.update_task_execution_state(
        "t1", json.dumps({"lease_id": "new-lease"}), expected_lease_id=None
    )
    before = _state(repo)
    assert repo.update_task_execution_state(
        "t1", json.dumps({"lease_id": "old-lease"}), expected_lease_id="old-lease"
    ) is False
    assert _state(repo)["lease_id"] == before["lease_id"] == "new-lease"


def test_finish_run_releases_lease(repo: Repository) -> None:
    tracker = TaskExecutionTracker(repo, "t1", lease_seconds=120)
    tracker.start_run()
    tracker.finish_run()

    state = _state(repo)
    assert state["finished_at"]
    assert state["lease_expires_at"] is None
    assert json.loads(json.dumps(state))  # 状态仍可序列化/供前端读取
