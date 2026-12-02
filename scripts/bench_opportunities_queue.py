"""T06886：机会队列 20k 候选基准（旧全量路径 vs SQL 下推路径）。

用法（仓库根目录）：
    .venv\\Scripts\\python.exe scripts\\bench_opportunities_queue.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient

from xianyu_hunter.config import Settings
from xianyu_hunter.infra.db_models import EvaluationRow, ItemRow, _utcnow
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

TOKEN = "bench-token"
N = 20000


def main() -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        repo = Repository(str(Path(d) / "bench.db"))
        repo.upsert_task({
            "id": "t1", "name": "机会任务", "keyword": "k", "max_price": 200.0,
            "cron": "*/1 * * * *", "use_cron": 0, "interval_seconds": 60.0,
            "mode": "confirm", "status": "running", "user_id": "default",
        })
        now = _utcnow()
        with repo.engine.begin() as conn:
            for start in range(0, N, 2000):
                items = [{
                    "id": f"bulk-{i:05d}", "task_id": "t1", "title": f"批量商品-{i}",
                    "price": 100.0, "first_seen": now - timedelta(minutes=i % 600),
                    "last_seen": now, "is_sold": 0, "want_cnt": 5, "view_cnt": 100,
                    "data_source": "search", "user_id": "default",
                } for i in range(start, min(start + 2000, N))]
                evals = [{
                    "item_id": f"bulk-{i:05d}", "score": 90, "risk_level": "low",
                    "created_at": now, "user_id": "default",
                } for i in range(start, min(start + 2000, N))]
                conn.execute(ItemRow.__table__.insert().values(items))
                conn.execute(EvaluationRow.__table__.insert().values(evals))

        settings = Settings(web_token=TOKEN)

        class FakeContainer:
            def __init__(self, r):
                self.repo = r
                self.notifier_hub = type("H", (), {"notifiers": []})()
                self.collector = type("C", (), {"browser": None})()

        fake = FakeContainer(repo)
        app.dependency_overrides[get_container] = lambda: fake

        import xianyu_hunter.web.app as app_mod
        import xianyu_hunter.web.routes.api_opportunities as opp_api

        app_mod.get_settings = lambda: settings
        sys.modules["xianyu_hunter.config"].get_settings = lambda: settings

        client = TestClient(app, raise_server_exceptions=False)
        headers = {"Authorization": f"Bearer {TOKEN}"}

        def bench(label: str, threshold: int, rounds: int) -> None:
            opp_api._QUEUE_PUSHDOWN_THRESHOLD = threshold
            times = []
            for _ in range(rounds):
                t0 = time.perf_counter()
                resp = client.get("/api/opportunities?limit=50", headers=headers)
                elapsed = (time.perf_counter() - t0) * 1000
                assert resp.status_code == 200, resp.text
                data = resp.json()
                assert data["total"] == N, (label, data["total"])
                assert len(data["items"]) == 50
                times.append(elapsed)
            s = sorted(times)
            p95 = s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]
            print(json.dumps({
                "label": label, "rounds": rounds, "ms": [round(x, 2) for x in times],
                "p50": round(s[len(s) // 2], 2), "p95": round(p95, 2),
                "ids": [x["item_id"] for x in data["items"][:10]],
            }, ensure_ascii=False))

        bench("baseline_20k", 10**9, 2)
        bench("pushdown_20k", 1000, 3)
        repo.engine.dispose()


if __name__ == "__main__":
    main()
