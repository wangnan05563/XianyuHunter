from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from xianyu_hunter.config import Settings
from xianyu_hunter.container import Container
from xianyu_hunter.domain.task import Task, TaskConfig, TaskMode
from xianyu_hunter.infra.db_models import init_db
from xianyu_hunter.infra.event_bus import EventBus
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.infra.yaml_config import AppConfig
from xianyu_hunter.modules.price_strategy import PriceConfig, PriceStrategy
from xianyu_hunter.modules.scheduler import TaskScheduler
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.routes import api_templates


TOKEN = "test-token-fr20"
HEADERS = {"Authorization": f"Bearer {TOKEN}"}
CONFIG_FIELDS = ("search_config", "price_config", "antidetect_config", "eval_config")


def make_task(task_id: str = "t1", **overrides) -> dict:
    values = {
        "id": task_id,
        "name": "相机监控",
        "keyword": "索尼相机",
        "min_price": 100,
        "max_price": 500,
        "max_publish_days": 7,
        "mode": "notify",
        "status": "running",
        "region": "上海",
        "exclude_words": json.dumps(["维修", "配件"], ensure_ascii=False),
        "search_filters": json.dumps(["personal_idle"]),
        "cron": "*/15 * * * *",
        "use_cron": 1,
        "interval_seconds": 120,
        "jitter_seconds": 10,
        "quiet_hours_start": "22:00",
        "quiet_hours_end": "08:00",
        "eval_threshold": 75,
        "ai_prompt": "优先个人卖家",
        "notify_bargain_only": 1,
        "auto_buy_bargain_only": 0,
        "dry_run": 0,
        "search_config": json.dumps({"max_pages": 2}),
        "price_config": json.dumps({"market_ratio": 0.8}),
        "antidetect_config": None,
        "eval_config": json.dumps({"auto_collect_official": True}),
        "notifier_channels": json.dumps(["bark"]),
        "execution_state": json.dumps({"phase": "search", "percent": 20}),
        "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
        "user_id": "default",
    }
    values.update(overrides)
    return values


@pytest.fixture
def client(tmp_path):
    repo = Repository(str(tmp_path / "fr20.db"))
    settings = Settings(web_token=TOKEN)
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr("xianyu_hunter.config.get_settings", lambda: settings)
    monkeypatch.setattr("xianyu_hunter.web.app.get_settings", lambda: settings, raising=False)
    fake = SimpleNamespace(repo=repo, collector=None, scheduler=None)

    class Scheduler:
        def update_task(self, task_id, updates):
            self.task_id = task_id
            self.updates = updates

    fake.scheduler = Scheduler()
    fake.scheduler_calls = []
    original_update = fake.scheduler.update_task

    def record_update(task_id, updates):
        fake.scheduler_calls.append((task_id, updates))
        original_update(task_id, updates)

    fake.scheduler.update_task = record_update

    def container():
        return fake

    app.dependency_overrides[get_container] = container
    yield TestClient(app, raise_server_exceptions=False), repo, fake
    app.dependency_overrides.clear()
    repo.engine.dispose()
    monkeypatch.undo()


def test_clone_preserves_configuration_but_not_runtime_state(client):
    http, repo, _ = client
    source = make_task()
    repo.upsert_task(source)
    response = http.post("/api/tasks/t1/clone", json={"name": "相机副本"}, headers=HEADERS)
    assert response.status_code == 200, response.text
    cloned = repo.get_task(response.json()["id"])
    assert cloned is not None
    for field in (
        "keyword", "min_price", "max_price", "max_publish_days", "mode", "region",
        "cron", "use_cron", "interval_seconds", "jitter_seconds", "quiet_hours_start",
        "quiet_hours_end", "eval_threshold", "ai_prompt", "notify_bargain_only",
        "auto_buy_bargain_only", *CONFIG_FIELDS,
    ):
        assert cloned[field] == source[field], field
    for field in ("exclude_words", "search_filters", "notifier_channels"):
        cloned_value = cloned[field] if isinstance(cloned[field], list) else json.loads(cloned[field])
        source_value = source[field] if isinstance(source[field], list) else json.loads(source[field])
        assert cloned_value == source_value, field
    assert cloned["name"] == "相机副本"
    assert cloned["status"] == "paused"
    assert cloned["dry_run"] == 1
    assert cloned["execution_state"] is None
    assert cloned["id"] != source["id"]
    assert cloned["created_at"] != source["created_at"]


def test_clone_rejects_foreign_task_and_invalid_mode(client):
    http, repo, _ = client
    repo.upsert_task(make_task(user_id="other"))
    assert http.post("/api/tasks/t1/clone", json={}, headers=HEADERS).status_code == 403
    repo.upsert_task(make_task(mode="broken"))
    assert http.post("/api/tasks/t1/clone", json={}, headers=HEADERS).status_code == 400


def test_template_round_trip_full_configuration(client, tmp_path, monkeypatch):
    http, _, _ = client
    template_file = tmp_path / "user_templates.json"
    monkeypatch.setattr(api_templates, "USER_FILE", str(template_file))
    payload = make_task()
    for field in ("id", "user_id", "status", "created_at", "updated_at", "execution_state"):
        payload.pop(field)
    for field in ("exclude_words", "search_filters"):
        payload[field] = json.loads(payload[field])
    for field in CONFIG_FIELDS:
        payload[field] = json.loads(payload[field]) if payload[field] else None
    payload.update(icon="📷", category="摄影", use_cron=True, dry_run=True,
                   notify_bargain_only=True, auto_buy_bargain_only=False)
    response = http.post("/api/templates", json=payload, headers=HEADERS)
    assert response.status_code == 200, response.text
    template_id = response.json()["id"]
    listing = http.get("/api/templates", headers=HEADERS).json()["items"]
    saved = next(item for item in listing if item["id"] == template_id)
    for field in ("keyword", "min_price", "max_price", "max_publish_days", "exclude_words",
                  "search_filters", "eval_threshold", "ai_prompt", "cron", "use_cron",
                  "interval_seconds", "quiet_hours_start", "quiet_hours_end", "eval_config"):
        assert saved[field] == payload[field], field
    create = http.post("/api/tasks", json={k: v for k, v in saved.items()
                       if k not in {"id", "icon", "category", "is_preset", "created_at"}},
                       headers=HEADERS)
    assert create.status_code == 200, create.text
    assert json.loads(create.json()["task"]["exclude_words"]) == payload["exclude_words"]


def test_presets_include_category_filters_and_evaluation_rules():
    with open(api_templates.PRESET_FILE, encoding="utf-8") as stream:
        presets = yaml.safe_load(stream)
    assert len(presets) >= 8
    for template in presets:
        assert template["exclude_words"], template["name"]
        assert 0 <= template["eval_threshold"] <= 100, template["name"]
        assert template["max_publish_days"] >= 1, template["name"]
        assert isinstance(template["eval_config"], dict), template["name"]


def test_batch_preview_returns_task_diffs_without_writes(client):
    http, repo, _ = client
    repo.upsert_task(make_task())
    repo.upsert_task(make_task("t2", keyword="佳能相机"))
    response = http.post("/api/tasks/batch-preview", json={
        "task_ids": ["t1", "t2"],
        "updates": {"max_price": 800, "dry_run": True},
    }, headers=HEADERS)
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["dangerous"] is True
    assert preview["dangerous_fields"] == ["dry_run"]
    assert len(preview["tasks"]) == 2
    assert preview["changed_count"] == 2
    assert all(isinstance(item["updated_at"], str) for item in preview["tasks"])
    assert preview["tasks"][0]["changes"] == [
        {"field": "max_price", "label": "最高价", "old": 500, "new": 800, "dangerous": False},
        {"field": "dry_run", "label": "演练模式", "old": 0, "new": True, "dangerous": True},
    ]
    assert repo.get_task("t1")["max_price"] == 500


def test_batch_apply_requires_confirmation_for_real_dangerous_changes(client):
    http, repo, _ = client
    repo.upsert_task(make_task())
    body = {"task_ids": ["t1"], "updates": {"dry_run": True}}
    denied = http.post("/api/tasks/batch-edit", json=body, headers=HEADERS)
    assert denied.status_code == 409, denied.text
    assert repo.get_task("t1")["dry_run"] == 0
    accepted = http.post("/api/tasks/batch-edit", json={**body, "confirm_dangerous": True}, headers=HEADERS)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["updated_count"] == 1
    assert accepted.json()["tasks"][0]["id"] == "t1"
    assert repo.get_task("t1")["dry_run"] == 1


def test_batch_same_dangerous_value_does_not_require_confirmation(client):
    http, repo, fake = client
    repo.upsert_task(make_task())
    response = http.post("/api/tasks/batch-edit", json={
        "task_ids": ["t1"], "updates": {"dry_run": False},
    }, headers=HEADERS)
    assert response.status_code == 200, response.text
    assert response.json()["dangerous"] is False
    assert response.json()["changed_count"] == 0
    assert response.json()["updated_count"] == 0
    assert not fake.scheduler_calls


def test_batch_validation_is_atomic_and_checks_ownership(client):
    http, repo, _ = client
    repo.upsert_task(make_task())
    repo.upsert_task(make_task("t2", user_id="other"))
    response = http.post("/api/tasks/batch-edit", json={
        "task_ids": ["t1", "t2"], "updates": {"max_price": 900},
    }, headers=HEADERS)
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["errors"] == [{"id": "t2", "message": "无权访问此任务"}]
    assert repo.get_task("t1")["max_price"] == 500
    invalid = http.post("/api/tasks/batch-edit", json={
        "task_ids": ["t1"], "updates": {"min_price": 1000},
    }, headers=HEADERS)
    assert invalid.status_code == 409, invalid.text
    assert repo.get_task("t1")["min_price"] == 100


def test_batch_rechecks_ownership_before_write(client, monkeypatch):
    http, repo, _ = client
    repo.upsert_task(make_task())
    original_update = repo.update_task_configs

    def changing_owner(changes, user_id):
        with repo.engine.begin() as conn:
            conn.execute(text("UPDATE tasks SET user_id = 'other' WHERE id = 't1'"))
        return original_update(changes, user_id)

    monkeypatch.setattr(repo, "update_task_configs", changing_owner)
    response = http.post("/api/tasks/batch-edit", json={
        "task_ids": ["t1"], "updates": {"max_price": 900},
    }, headers=HEADERS)
    assert response.status_code == 403, response.text
    assert repo.get_task("t1")["max_price"] == 500


def test_batch_validates_merged_quiet_hours_and_price(client):
    http, repo, _ = client
    repo.upsert_task(make_task(quiet_hours_start=None, quiet_hours_end=None, max_price=500))
    for updates in ({"quiet_hours_start": "22:00"}, {"min_price": 600}):
        response = http.post("/api/tasks/batch-preview", json={
            "task_ids": ["t1"], "updates": updates,
        }, headers=HEADERS)
        assert response.status_code == 200
        assert response.json()["errors"][0]["message"]


def test_batch_rejects_concurrent_execution_state_update(client, monkeypatch):
    http, repo, _ = client
    repo.upsert_task(make_task())
    original_update = repo.update_task_configs

    def concurrent_execution_update(changes, user_id):
        repo.update_task_execution_state("t1", json.dumps({"phase": "evaluate", "percent": 80}))
        return original_update(changes, user_id)

    monkeypatch.setattr(repo, "update_task_configs", concurrent_execution_update, raising=False)
    response = http.post("/api/tasks/batch-edit", json={
        "task_ids": ["t1"], "updates": {"max_price": 900},
    }, headers=HEADERS)
    assert response.status_code == 409, response.text
    assert repo.get_task("t1")["max_price"] == 500
    assert repo.get_task("t1")["execution_state"] == {"phase": "evaluate", "percent": 80}


def test_batch_empty_selection_is_rejected(client):
    http, _, _ = client
    response = http.post("/api/tasks/batch-edit", json={"task_ids": []}, headers=HEADERS)
    assert response.status_code == 422


def test_batch_updates_running_worker_configuration(client):
    http, repo, fake = client
    repo.upsert_task(make_task())
    response = http.post("/api/tasks/batch-edit", json={
        "task_ids": ["t1"], "updates": {
            "keyword": "新关键词", "mode": "confirm", "exclude_words": ["假货"],
            "eval_threshold": 90,
        },
        "confirm_dangerous": True,
    }, headers=HEADERS)
    assert response.status_code == 200, response.text
    task_id, updates = fake.scheduler_calls[-1]
    assert task_id == "t1"
    assert updates["keyword"] == "新关键词"
    assert updates["exclude_words"] == '["假货"]'


def test_scheduler_hot_update_copies_non_schedule_fields_to_both_tasks(tmp_path):
    async def scenario():
        task = Task(id="t1", name="test", keyword="old", mode=TaskMode.NOTIFY_ONLY)
        worker_task = Task(id="t1", name="test", keyword="old", mode=TaskMode.NOTIFY_ONLY)
        worker = SimpleNamespace(
            task=worker_task,
            config=TaskConfig(),
            price=PriceStrategy(PriceConfig(max_price=500, market_ratio=0.9)),
        )
        repo = Repository(str(tmp_path / "scheduler-runtime.db"))
        container = Container(
            config=AppConfig(),
            repo=repo,
            event_bus=EventBus(),
            price_strategy=PriceStrategy(PriceConfig(market_ratio=0.9)),
        )
        scheduler = TaskScheduler()
        scheduler.set_runtime_config_builder(
            lambda current: container.build_task_runtime_config(asdict(current))
        )
        await scheduler.register(task, worker)
        scheduler.update_task("t1", {
            "keyword": "new", "mode": "confirm", "exclude_words": ["fake"],
            "eval_threshold": 88, "dry_run": True, "max_price": 900,
            "search_config": {"max_pages": 3, "page_size": 20},
            "price_config": {"market_ratio": 0.7},
        })
        assert task.keyword == worker_task.keyword == "new"
        assert task.mode == worker_task.mode == TaskMode.CONFIRM
        assert task.exclude_words == worker_task.exclude_words == ["fake"]
        assert task.eval_threshold == worker_task.eval_threshold == 88
        assert task.dry_run is worker_task.dry_run is True
        assert worker.price.config.max_price == 900
        assert worker.price.config.market_ratio == 0.7
        assert worker.config.search_max_pages == 3
        assert worker.config.search_page_size == 20
        repo.engine.dispose()
    asyncio.run(scenario())


def test_batch_repository_write_is_transactional(tmp_path):
    db_path = str(tmp_path / "atomic.db")
    init_db(db_path)
    repo = Repository(db_path)
    repo.upsert_task(make_task())
    repo.upsert_task(make_task("t2", name="第二任务"))
    first_version = repo.get_task("t1")["updated_at"]
    stale_version = repo.get_task("t2")["updated_at"]
    repo.update_task_execution_state("t2", json.dumps({"phase": "search", "percent": 20}))
    failures = repo.update_task_configs([
        ("t1", {"max_price": 900}, first_version),
        ("t2", {"max_price": 900}, stale_version),
    ], user_id="default")
    assert failures == {"t2": "conflict"}
    assert repo.get_task("t1")["max_price"] == 500
    assert repo.get_task("t2")["max_price"] == 500
    assert repo.get_task("t2")["execution_state"] == {"phase": "search", "percent": 20}
    repo.engine.dispose()
