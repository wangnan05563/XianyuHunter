# scripts/perf/nfr_bench_t06803.py
"""T06803 NFR-01/NFR-02 基准脚本（四期性能验收证据）

用法：PYTHONPATH=backend .venv/Scripts/python.exe scripts/perf/nfr_bench_t06803.py [--items 1000] [--price-rows 2000] [--soak-seconds 30]

指标口径：
- NFR-01: /api/stats 首屏 ≤1200ms(P95)；/api/opportunities(1000 条内) ≤500ms；
  /api/v3/price-intelligence?days=90 ≤200ms
- NFR-02: 短程 soak 代理（并发压 30s）：进程 RSS < 2GB、CPU 峰值记录；
  24h×50 任务真 soak 属【缺环境】，另行派生单承接。
"""
import argparse
import json
import statistics
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from starlette.testclient import TestClient

from xianyu_hunter.config import get_settings
from xianyu_hunter.infra.db_models import Base
from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.web.app import app
from xianyu_hunter.web.deps import get_container

NFR = {"stats_ms": 1200, "opportunities_ms": 500, "price_chart_ms": 200, "soak_rss_mb": 2048}


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def seed(repo: Repository, n_items: int, n_price: int) -> None:
    repo.upsert_task({
        "id": "bt1", "name": "压测任务", "keyword": "bench", "max_price": 500.0,
        "cron": "*/5 * * * *", "use_cron": 0, "interval_seconds": 300.0,
        "mode": "confirm", "status": "running", "user_id": "default",
    })
    risk = ["low", "medium", "high", "extreme"]
    now = _utcnow()
    for i in range(n_items):
        iid = f"bi{i}"
        repo.upsert_item({
            "id": iid, "task_id": "bt1", "title": f"压测商品-{i}", "price": 50.0 + (i % 400),
            "first_seen": now - timedelta(minutes=i % 600), "last_seen": now,
            "is_sold": 0, "user_id": "default", "want_cnt": i % 50, "view_cnt": i * 3 % 1000,
            "seller_id": f"bs{i % 20}",
        })
        repo.save_evaluation({
            "item_id": iid, "score": 40 + (i % 56), "risk_level": risk[i % 4],
            "created_at": now - timedelta(minutes=i % 600), "user_id": "default",
            "dimension_scores": json.dumps({"price": i % 100}),
        })
    for i in range(n_items % 40):
        repo.upsert_order({
            "id": f"bo{i}", "item_id": f"bi{i}", "task_id": "bt1", "price": 120.0,
            "status": "succeeded", "type": "real", "created_at": now, "user_id": "default",
        })
    ph = Base.metadata.tables["price_history"]
    cols = {c.name for c in ph.columns}
    with repo.engine.begin() as conn:
        rows = []
        base = {"item_id": "bp1", "user_id": "default"}
        for j in range(n_price):
            r = dict(base)
            r.update({
                "captured_at": now - timedelta(hours=90 * 24 / max(n_price, 1) * j / 90.0),
                "price": 100.0 + (j % 50) + (j % 7) * 0.5,
                "source": "bench",
            })
            rows.append({k: v for k, v in r.items() if k in cols})
        conn.execute(ph.insert(), rows)


def run(fn, n=25, warm=5):
    ts = []
    cold_ms = None
    for k in range(n + warm):
        t0 = time.perf_counter()
        fn()
        dt = (time.perf_counter() - t0) * 1000
        if k == 0:
            cold_ms = round(dt, 1)  # NFR-01：冷启动（含缓存未命中）单独记录
        if k >= warm:
            ts.append(dt)
    ts.sort()
    return {
        "cold_start_ms": cold_ms,
        "p50_ms": round(statistics.median(ts), 1),
        "p95_ms": round(ts[int(len(ts) * 0.95) - 1], 1),
        "max_ms": round(ts[-1], 1),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", type=int, default=1000)
    ap.add_argument("--price-rows", type=int, default=2000)
    ap.add_argument("--soak-seconds", type=int, default=30)
    ap.add_argument("--out", default="scripts/perf/out/nfr_t06803_report.json")
    args = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="nfr_t06803_")
    repo = Repository(str(Path(tmp) / "bench.db"))
    t0 = time.perf_counter()
    seed(repo, args.items, args.price_rows)
    seed_s = round(time.perf_counter() - t0, 1)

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

    report = {"seed_seconds": seed_s, "items": args.items, "price_rows": args.price_rows}

    def stats():
        r = client.get("/api/stats", headers=headers)
        assert r.status_code == 200, r.text[:200]

    def opps():
        r = client.get("/api/opportunities?limit=200", headers=headers)
        assert r.status_code == 200, r.text[:200]
        report.setdefault("_opp_total", len(r.json().get("items", r.json()) if isinstance(r.json(), (dict, list)) else []))

    def price():
        r = client.get("/api/v3/price-intelligence/bp1?days=90", headers=headers)
        assert r.status_code == 200, f"price chart HTTP {r.status_code}: {r.text[:300]}"

    report["stats"] = run(stats)
    report["opportunities"] = run(opps)
    report["price_chart_90d"] = run(price, n=40)

    checks = {
        "NFR-01 stats P95<=1200ms": report["stats"]["p95_ms"] <= NFR["stats_ms"],
        "NFR-01 opportunities P95<=500ms": report["opportunities"]["p95_ms"] <= NFR["opportunities_ms"],
        "NFR-01 price chart P95<=200ms": report["price_chart_90d"]["p95_ms"] <= NFR["price_chart_ms"],
    }

    # NFR-02 短程 soak 代理：8 线程并发压测混合读端点 soak_seconds，psutil 采样本进程
    stop = threading.Event()
    samples = []
    try:
        import psutil

        proc = psutil.Process()

        def sampler():
            while not stop.wait(0.5):
                samples.append({
                    "rss_mb": round(proc.memory_info().rss / 1048576, 1),
                    "cpu": proc.cpu_percent(interval=None),
                })

        th = threading.Thread(target=sampler, daemon=True)
        th.start()
    except ImportError:
        psutil = None

    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=8)
    end = time.monotonic() + args.soak_seconds
    req_n = 0
    while time.monotonic() < end:
        fs = [pool.submit(f) for f in (stats, opps, price) for _ in range(4)]
        req_n += len(fs)
        for x in fs:
            x.result()
    stop.set()
    pool.shutdown(wait=False)
    if psutil:
        peak_rss = max(s["rss_mb"] for s in samples) if samples else None
        peak_cpu = max(s["cpu"] for s in samples) if samples else None
        report["soak_proxy"] = {
            "seconds": args.soak_seconds, "requests": req_n,
            "peak_rss_mb": peak_rss, "peak_cpu_pct": round(peak_cpu, 1) if peak_cpu else None,
            "samples": len(samples),
        }
        checks["NFR-02 proxy peak RSS < 2048MB"] = peak_rss is not None and peak_rss < NFR["soak_rss_mb"]

    report["checks"] = checks
    app.dependency_overrides.clear()
    repo.engine.dispose()

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not all(checks.values()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
