from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from xianyu_hunter.config import get_settings
from xianyu_hunter.domain.task import Task, TaskConfig, TaskMode
from xianyu_hunter.infra.db_models import init_db
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.schedule_policy import compute_next_run
from xianyu_hunter.modules.scheduler import TaskScheduler
from xianyu_hunter.web.app import create_app
from xianyu_hunter.web.deps import get_container


def test_jitter_is_repeatable_and_bounded():
    task = {"id": "t1", "use_cron": True, "cron": "*/5 * * * *", "interval_seconds": 60,
            "jitter_seconds": 30, "quiet_hours_start": None, "quiet_hours_end": None}
    now = datetime(2026, 11, 30, 1, 0, 1, tzinfo=timezone.utc)
    first = compute_next_run(task, now)
    assert first == compute_next_run(task, now)
    assert 300 <= (first - now).total_seconds() <= 330


def test_quiet_hours_cross_midnight_and_clear():
    task = {"id": "t1", "use_cron": False, "interval_seconds": 60, "jitter_seconds": 0,
            "quiet_hours_start": "22:00", "quiet_hours_end": "08:00"}
    assert compute_next_run(task, datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)) == datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)
    task.update(quiet_hours_start=None, quiet_hours_end=None)
    assert compute_next_run(task, datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc)) == datetime(2026, 11, 30, 23, 1, tzinfo=timezone.utc)


def test_schedule_hot_reload_wakes_wait():
    async def scenario():
        task = Task(id="t1", name="test", keyword="kw", mode=TaskMode.NOTIFY_ONLY, interval_seconds=3600)
        worker = SimpleNamespace(task=task, config=TaskConfig(interval_seconds=3600))
        scheduler = TaskScheduler()
        await scheduler.register(task, worker)
        handle = scheduler._require("t1")
        waiter = asyncio.create_task(scheduler._wait_for_next_round(handle, "t1"))
        await asyncio.sleep(0)
        scheduler.update_task("t1", {"interval_seconds": 30, "dry_run": True})
        await asyncio.wait_for(waiter, timeout=1)
        assert task.interval_seconds == 30
        assert worker.config.interval_seconds == 30
        assert task.dry_run is True
        assert handle.schedule_event.is_set()
    asyncio.run(scenario())


def test_schedule_hot_reload_wakes_wait_from_thread():
    async def scenario():
        task = Task(id="t1", name="test", keyword="kw", mode=TaskMode.NOTIFY_ONLY, interval_seconds=3600)
        worker = SimpleNamespace(task=task, config=TaskConfig(interval_seconds=3600))
        scheduler = TaskScheduler()
        await scheduler.register(task, worker)
        handle = scheduler._require("t1")
        handle.loop = asyncio.get_running_loop()
        waiter = asyncio.create_task(scheduler._wait_for_next_round(handle, "t1"))
        await asyncio.sleep(0)
        await asyncio.to_thread(scheduler.update_task, "t1", {"interval_seconds": 30})
        await asyncio.wait_for(waiter, timeout=1)
        assert task.interval_seconds == 30
        assert handle.config_revision == 1
    asyncio.run(scenario())


def test_pause_and_resume_wake_wait_and_recompute():
    async def scenario():
        task = Task(id="t1", name="test", keyword="kw", mode=TaskMode.NOTIFY_ONLY, interval_seconds=3600)
        worker = SimpleNamespace(task=task, config=TaskConfig(interval_seconds=3600))
        scheduler = TaskScheduler()
        scheduler._assert_global_collect_active = lambda: None
        scheduler._check_resume_allowed = lambda _task_id: None
        await scheduler.register(task, worker)
        handle = scheduler._require("t1")
        handle.loop = asyncio.get_running_loop()
        waiter = asyncio.create_task(scheduler._wait_for_next_round(handle, "t1"))
        await asyncio.sleep(0)
        old_next_run = handle.next_run_at
        scheduler.pause("t1")
        await asyncio.wait_for(waiter, timeout=1)
        assert handle.next_run_at is None
        assert task.status.value == "paused"
        waiter = asyncio.create_task(scheduler._wait_for_next_round(handle, "t1"))
        await asyncio.sleep(0)
        scheduler.resume("t1")
        await asyncio.wait_for(waiter, timeout=1)
        assert handle.next_run_at is None
        resumed_waiter = asyncio.create_task(scheduler._wait_for_next_round(handle, "t1"))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(resumed_waiter, timeout=0.05)
        assert handle.next_run_at is not None
        assert handle.next_run_at >= old_next_run
        assert task.status.value == "running"
    asyncio.run(scenario())


@pytest.fixture
def schedule_client(tmp_path):
    repo = Repository(str(tmp_path / "schedule.db"))
    scheduler = TaskScheduler()

    class Container:
        pass

    container = Container()
    container.repo = repo
    container.scheduler = scheduler
    app = create_app()
    app.dependency_overrides[get_container] = lambda: container
    with TestClient(app) as client:
        client.headers.update({"Authorization": f"Bearer {get_settings().web_token}"})
        yield client, repo, scheduler
    app.dependency_overrides.clear()
    repo.engine.dispose()


def test_schedule_fields_api_roundtrip_and_preview(schedule_client):
    client, repo, _ = schedule_client
    response = client.post("/api/tasks", json={"keyword": "kw", "interval_seconds": 60,
        "jitter_seconds": 20, "quiet_hours_start": "22:00", "quiet_hours_end": "08:00"})
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    assert task["dry_run"] == 1
    assert repo.get_task(task["id"])["jitter_seconds"] == 20
    preview = client.post("/api/tasks/schedule-preview", json={"interval_seconds": 60, "jitter_seconds": 20})
    assert preview.status_code == 200
    assert preview.json()["timezone"] == "UTC"
    assert preview.json()["next_run_at"]
    patched = client.patch(f"/api/tasks/{task['id']}", json={"interval_seconds": 120, "dry_run": False})
    assert patched.status_code == 200, patched.text
    assert client.get(f"/api/tasks/{task['id']}").json()["interval_seconds"] == 120
    assert client.get("/api/tasks").json()["items"][0]["next_run_at"]


def test_quiet_hours_partial_patch_and_validation(schedule_client):
    client, _, _ = schedule_client
    task_id = client.post("/api/tasks", json={"keyword": "kw", "quiet_hours_start": "22:00", "quiet_hours_end": "08:00"}).json()["task"]["id"]
    first_patch = client.patch(f"/api/tasks/{task_id}", json={"quiet_hours_start": "21:00"})
    assert first_patch.status_code == 200, first_patch.text
    assert client.patch(f"/api/tasks/{task_id}", json={"quiet_hours_end": "07:00"}).status_code == 200
    task = client.get(f"/api/tasks/{task_id}").json()
    assert task["quiet_hours_start"] == "21:00"
    assert task["quiet_hours_end"] == "07:00"
    assert client.patch(f"/api/tasks/{task_id}", json={"quiet_hours_start": None}).status_code == 422
    assert client.patch(f"/api/tasks/{task_id}", json={"quiet_hours_start": None, "quiet_hours_end": None}).status_code == 200
    assert client.post("/api/tasks/schedule-preview", json={"quiet_hours_start": "22:00"}).status_code == 422


def test_schedule_validation_and_migration(schedule_client, tmp_path):
    client, _, _ = schedule_client
    assert client.post("/api/tasks", json={"keyword": "kw", "quiet_hours_start": "22:00"}).status_code == 422
    assert client.post("/api/tasks", json={"keyword": "kw", "jitter_seconds": 301}).status_code == 422
    path = str(tmp_path / "migration.db")
    init_db(path)
    from sqlalchemy import create_engine
    engine = create_engine(f"sqlite:///{path}")
    assert {"jitter_seconds", "quiet_hours_start", "quiet_hours_end"} <= {c["name"] for c in inspect(engine).get_columns("tasks")}
    engine.dispose()
