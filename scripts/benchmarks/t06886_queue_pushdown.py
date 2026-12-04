r"""T06886：5k/20k 候选下机会队列“全量物化 vs SQL 下推”的 P95 对比。

用法：.venv\Scripts\python.exe scripts\benchmarks\t06886_queue_pushdown.py
输出：JSON（每个规模一组 baseline/pushdown P95 与 total），不写生产库。
"""
from __future__ import annotations

import json
import math
import os
import statistics
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import EvaluationRow, ItemRow, _utcnow
from xianyu_hunter.infra.repository import Repository
import xianyu_hunter.config as config_module
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container
import xianyu_hunter.web.routes.api_opportunities as opp_api

TOKEN = "bench-t06886"
REQUESTS = int(os.environ.get("T06886_REQUESTS", "15"))
WARMUP = 2


class _Container:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo

        class _Hub:
            notifiers: list = []

        class _Collector:
            browser = None

        self.notifier_hub = _Hub()
        self.collector = _Collector()


def _seed(repo: Repository, n: int) -> None:
    repo.upsert_task({
        "id": "t1", "name": "T06886 bench", "keyword": "bench", "max_price": 300.0,
        "cron": "*/1 * * * *", "use_cron": 0, "interval_seconds": 60.0,
        "mode": "notify", "status": "running", "user_id": "default",
    })
    now = _utcnow()
    items = []
    evals = []
    for i in range(n):
        first_seen = now - timedelta(seconds=(i % 800000) + 30)
        item_id = f"bench-{i:05d}"
        items.append({
            "id": item_id, "task_id": "t1", "title": f"基准商品 {i:05d}",
            "price": 100.0 + (i % 180), "region": "郑州", "seller_id": f"s{i % 50}",
            "want_cnt": 1, "view_cnt": 10, "first_seen": first_seen,
            "last_seen": first_seen, "is_sold": 0, "user_id": "default",
            "data_source": "search",
        })
        evals.append({
            "item_id": item_id, "score": 90, "risk_level": "low",
            "created_at": now, "user_id": "default",
        })
    with repo.engine.begin() as conn:
        conn.execute(ItemRow.__table__.insert(), items)
        conn.execute(EvaluationRow.__table__.insert(), evals)


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return ordered[index]


def _measure(client: TestClient, path: str) -> tuple[float, float, int]:
    for _ in range(WARMUP):
        client.get(path, headers={"Authorization": f"Bearer {TOKEN}"})
    times = []
    total = 0
    for _ in range(REQUESTS):
        started = time.perf_counter()
        resp = client.get(path, headers={"Authorization": f"Bearer {TOKEN}"})
        times.append((time.perf_counter() - started) * 1000)
        resp.raise_for_status()
        total = resp.json()["total"]
    return _p95(times), statistics.mean(times), total


def _run(n: int) -> dict:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        print(f"[t06886] seed {n} ...", file=sys.stderr, flush=True)
        repo = Repository(str(Path(d) / "bench.db"))
        _seed(repo, n)
        print(f"[t06886] seeded {n}", file=sys.stderr, flush=True)
        fake = _Container(repo)
        app.dependency_overrides[get_container] = lambda: fake
        settings = Settings(web_token=TOKEN)
        original_get = config_module.get_settings
        config_module.get_settings = lambda: settings
        try:
            client = TestClient(app, raise_server_exceptions=False)
            path = "/api/opportunities?limit=50&offset=100&status=pending&sort=score"
            old_threshold = opp_api._QUEUE_PUSHDOWN_THRESHOLD
            try:
                opp_api._QUEUE_PUSHDOWN_THRESHOLD = 10**9
                print(f"[t06886] baseline {n} ...", file=sys.stderr, flush=True)
                baseline_p95, baseline_avg, baseline_total = _measure(client, path)
                print(
                    f"[t06886] baseline {n}: p95={baseline_p95:.1f}ms total={baseline_total}",
                    file=sys.stderr, flush=True,
                )
                opp_api._QUEUE_PUSHDOWN_THRESHOLD = 1000
                print(f"[t06886] pushdown {n} ...", file=sys.stderr, flush=True)
                push_p95, push_avg, push_total = _measure(client, path)
                print(
                    f"[t06886] pushdown {n}: p95={push_p95:.1f}ms total={push_total}",
                    file=sys.stderr, flush=True,
                )
            finally:
                opp_api._QUEUE_PUSHDOWN_THRESHOLD = old_threshold
        finally:
            config_module.get_settings = original_get
            app.dependency_overrides.clear()
            repo.engine.dispose()
    return {
        "candidates": n,
        "baseline_p95_ms": round(baseline_p95, 2),
        "baseline_avg_ms": round(baseline_avg, 2),
        "pushdown_p95_ms": round(push_p95, 2),
        "pushdown_avg_ms": round(push_avg, 2),
        "speedup_p95": round(baseline_p95 / push_p95, 2) if push_p95 else None,
        "total_match": baseline_total == push_total == n,
    }


def main() -> None:
    sizes_env = os.environ.get("T06886_SIZES", "5000,20000")
    sizes = [int(value) for value in sizes_env.split(",") if value.strip()]
    results = [_run(size) for size in sizes]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
