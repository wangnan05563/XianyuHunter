"""T06886：机会队列分页下推基准（5k / 20k 候选量）。

用法：
    PYTHONPATH=backend .venv/Scripts/python.exe scripts/perf/queue_page_t06886.py --items 5000
    PYTHONPATH=backend .venv/Scripts/python.exe scripts/perf/queue_page_t06886.py --items 20000

对比口径：
- baseline：临时替换 _queue_scope_counts 返回空计数，强制走旧的全量物化路径；
- pushdown：真实走 SQL 下推 + LIMIT/OFFSET。
两端点分别测 `limit=50` 默认综合排序与 `status=pending`，输出 P50/P95 及首页 ID 一致性。
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from starlette.testclient import TestClient

from xianyu_hunter.config import get_settings
from xianyu_hunter.infra.db_models import EvaluationRow, ItemRow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container
from xianyu_hunter.web.routes import api_opportunities as opp_api


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def seed(repo: Repository, n_items: int) -> None:
    now = _utcnow()
    repo.upsert_task({
        "id": "queue-bench", "name": "队列压测", "keyword": "bench", "max_price": 500.0,
        "cron": "*/5 * * * *", "use_cron": 0, "interval_seconds": 300.0,
        "mode": "confirm", "status": "running", "user_id": "default",
    })
    items = []
    evals = []
    for i in range(n_items):
        iid = f"qi{i:05d}"
        ts = now - timedelta(minutes=i % 600)
        items.append({
            "id": iid, "task_id": "queue-bench", "title": f"队列商品-{i}",
            "price": 50.0 + (i % 400), "first_seen": ts, "last_seen": now,
            "want_cnt": i % 50, "view_cnt": i * 3 % 1000, "is_sold": 0,
            "user_id": "default",
        })
        evals.append({
            "item_id": iid, "score": 90, "risk_level": "low",
            "created_at": now, "user_id": "default",
        })
    with repo.engine.begin() as conn:
        conn.execute(ItemRow.__table__.insert(), items)
        conn.execute(EvaluationRow.__table__.insert(), evals)


def measure(client: TestClient, headers: dict[str, str], path: str, rounds: int = 10) -> dict:
    print(f"  warmup {path}", flush=True)
    client.get(path, headers=headers)
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        resp = client.get(path, headers=headers)
        samples.append((time.perf_counter() - t0) * 1000)
        assert resp.status_code == 200, resp.text[:300]
    samples.sort()
    idx = min(len(samples) - 1, math.ceil(0.95 * len(samples)) - 1)
    return {
        "p50_ms": round(statistics.median(samples), 1),
        "p95_ms": round(samples[idx], 1),
        "max_ms": round(samples[-1], 1),
        "rounds": rounds,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", type=int, required=True)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="queue_t06886_")
    repo = Repository(str(Path(tmp) / "bench.db"))
    t0 = time.perf_counter()
    seed(repo, args.items)
    print(f"seeded {args.items} in {time.perf_counter() - t0:.1f}s", flush=True)

    class _FakeContainer:
        def __init__(self, r):
            self.repo = r

            class _H:
                notifiers = []

            self.notifier_hub = _H()

            class _C:
                browser = None

            self.collector = _C()

    app.dependency_overrides[get_container] = lambda: _FakeContainer(repo)
    client = TestClient(app, raise_server_exceptions=False)
    headers = {"Authorization": f"Bearer {get_settings().web_token}"}
    print("client ready", flush=True)
    seed_s = round(time.perf_counter() - t0, 1)

    report = {"items": args.items, "seed_seconds": seed_s, "cases": {}}
    endpoints = {
        "default": "/api/opportunities?limit=50",
        "pending": "/api/opportunities?limit=50&status=pending",
    }
    original_counts = opp_api._queue_scope_counts
    try:
        # baseline：跳过新增的轻量计数查询，强制走旧路径。
        opp_api._queue_scope_counts = lambda *a, **k: {key: 0 for key in opp_api._STATUS_LABELS}
        baseline = {}
        for name, path in endpoints.items():
            print(f"baseline {name}", flush=True)
            baseline[name] = {
                "perf": measure(client, headers, path),
                "body": client.get(path, headers=headers).json(),
            }
        opp_api._queue_scope_counts = original_counts

        pushdown = {}
        for name, path in endpoints.items():
            print(f"pushdown {name}", flush=True)
            pushdown[name] = {
                "perf": measure(client, headers, path),
                "body": client.get(path, headers=headers).json(),
            }
    finally:
        opp_api._queue_scope_counts = original_counts

    for name in endpoints:
        b = baseline[name]
        p = pushdown[name]
        same_top = [item["item_id"] for item in b["body"]["items"][:10]] == [
            item["item_id"] for item in p["body"]["items"][:10]
        ]
        report["cases"][name] = {
            "baseline": b["perf"],
            "pushdown": p["perf"],
            "speedup_p95": round(b["perf"]["p95_ms"] / max(p["perf"]["p95_ms"], 0.1), 2),
            "same_total": b["body"]["total"] == p["body"]["total"],
            "same_top10": same_top,
            "total": p["body"]["total"],
            "counts": p["body"]["counts"],
        }

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    app.dependency_overrides.clear()
    repo.engine.dispose()


if __name__ == "__main__":
    main()
