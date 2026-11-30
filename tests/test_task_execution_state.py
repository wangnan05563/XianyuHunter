"""T06781: 六阶段任务执行快照的持久化与 Worker 插桩。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from xianyu_hunter.domain.task import TaskMode
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.task_execution import STAGE_DEFINITIONS, TaskExecutionTracker
from xianyu_hunter.modules.worker import TaskWorker
from test_worker_scheduler import (
    FakeCollector,
    FakeDedup,
    FakeEvaluator,
    FakePriceStrategy,
    make_item,
    make_detail,
    make_seller,
    make_task,
)


@pytest.fixture
def repo(tmp_path: Path) -> Repository:
    repository = Repository(str(tmp_path / "execution.db"))
    repository.upsert_task({"id": "t1", "name": "任务", "keyword": "iPhone", "mode": "notify"})
    yield repository
    repository.engine.dispose()


def test_snapshot_round_trip_and_pause_preserves_state(repo: Repository) -> None:
    tracker = TaskExecutionTracker(repo, "t1")
    tracker.start_run()
    tracker.complete_stage("collect")
    tracker.start_stage("dedup")
    tracker.complete_stage("dedup")
    tracker.fail_stage("evaluate", "评估服务不可用")
    tracker.finish_run()

    loaded = repo.get_task("t1")
    assert loaded is not None
    state = loaded["execution_state"]
    assert [stage["key"] for stage in state["stages"]] == [key for key, _ in STAGE_DEFINITIONS]
    assert [stage["label"] for stage in state["stages"]] == [label for _, label in STAGE_DEFINITIONS]
    assert state["status"] == "error"
    assert state["current_stage"] == "evaluate"
    assert state["stages"][2]["status"] == "failed"
    assert state["stages"][2]["failure_reason"] == "评估服务不可用"
    assert all(stage["duration_ms"] >= 0 for stage in state["stages"])

    repo.update_task_status("t1", "paused")
    assert repo.get_task("t1")["execution_state"] == state
    assert repo.list_tasks_with_last_seen()[0]["execution_state"] == state


def test_empty_run_marks_unexecuted_stages_skipped(repo: Repository) -> None:
    tracker = TaskExecutionTracker(repo, "t1")
    tracker.start_run()
    tracker.complete_stage("collect")
    tracker.start_stage("dedup")
    tracker.complete_stage("dedup")
    tracker.finish_run()

    state = repo.get_task("t1")["execution_state"]
    statuses = {stage["key"]: stage["status"] for stage in state["stages"]}
    assert statuses == {
        "collect": "done",
        "dedup": "done",
        "evaluate": "skipped",
        "decide": "skipped",
        "execute": "skipped",
        "review": "skipped",
    }
    assert state["status"] == "completed"
    assert state["finished_at"] is not None


def test_finish_without_start_preserves_previous_snapshot(repo: Repository) -> None:
    tracker = TaskExecutionTracker(repo, "t1")
    tracker.start_run()
    tracker.fail_stage("evaluate", "评估服务不可用")
    tracker.finish_run()
    previous = repo.get_task("t1")["execution_state"]

    tracker.reset_run()
    tracker.finish_run()

    assert repo.get_task("t1")["execution_state"] == previous


def test_failure_survives_later_stage_success(repo: Repository) -> None:
    tracker = TaskExecutionTracker(repo, "t1")
    tracker.start_run()
    tracker.complete_stage("collect")
    tracker.start_stage("evaluate")
    tracker.fail_stage("evaluate", "首个商品评估失败")
    tracker.start_stage("evaluate")
    tracker.complete_stage("evaluate")
    tracker.start_stage("decide")
    tracker.complete_stage("decide")
    tracker.finish_run()

    state = repo.get_task("t1")["execution_state"]
    evaluate = next(stage for stage in state["stages"] if stage["key"] == "evaluate")
    assert state["status"] == "error"
    assert evaluate["status"] == "failed"
    assert evaluate["failure_reason"] == "首个商品评估失败"


@pytest.mark.asyncio
async def test_worker_persists_all_six_stages(repo: Repository) -> None:
    items = [make_item(0)]
    worker = TaskWorker(
        task=make_task(mode=TaskMode.NOTIFY_ONLY),
        collector=FakeCollector(
            items,
            details={items[0].id: make_detail(0)},
            sellers={items[0].seller_id: make_seller(0)},
        ),
        dedup=FakeDedup(),
        price_strategy=FakePriceStrategy(),
        evaluator=FakeEvaluator(),
        repo=repo,
    )

    await worker.run_once()

    state = repo.get_task("t1")["execution_state"]
    assert state["status"] == "completed"
    assert state["current_stage"] == "review"
    assert [stage["status"] for stage in state["stages"]] == ["done"] * 6
    assert all(stage["duration_ms"] >= 0 for stage in state["stages"])


@pytest.mark.asyncio
async def test_worker_failure_is_located_to_active_stage(repo: Repository) -> None:
    class BrokenCollector(FakeCollector):
        async def search(self, keyword: str, **kwargs):
            raise RuntimeError("浏览器连接失败")

    worker = TaskWorker(
        task=make_task(mode=TaskMode.NOTIFY_ONLY),
        collector=BrokenCollector([]),
        dedup=FakeDedup(),
        price_strategy=FakePriceStrategy(),
        evaluator=FakeEvaluator(),
        repo=repo,
    )

    with pytest.raises(RuntimeError, match="浏览器连接失败"):
        await worker.run_once()

    state = repo.get_task("t1")["execution_state"]
    failed = next(stage for stage in state["stages"] if stage["status"] == "failed")
    assert failed["key"] == "collect"
    assert "浏览器连接失败" in failed["failure_reason"]
    assert json.dumps(state, ensure_ascii=False)
