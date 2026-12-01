"""FR-18 代理健康池与限速控制 · 后端单元测试（T06795）

覆盖：
- ProxyPool 加权轮换 + 冷却 + 降级 + 重试上限
- DomainRateLimiter 每域 QPS + 队列上限 + 异步 + 熔断协同
- /api/v3/proxy-pool 五个端点契约
"""
from __future__ import annotations

import asyncio
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from xianyu_hunter.infra.db_models import Base, ProxyRow, _utcnow
from xianyu_hunter.modules import circuit_console, domain_rate_limiter, proxy_pool
from xianyu_hunter.modules.domain_rate_limiter import (
    DomainBusyError,
    DomainRateLimiter,
    DomainRule,
)
from xianyu_hunter.modules.proxy_pool import (
    COOLDOWN_BASE_SEC,
    COOLDOWN_TRIGGER_FAILS,
    MAX_ACQUIRE_PER_REQUEST,
    AllProxiesCooledDown,
    ProxyPool,
)


# ---------- fixtures ----------

@pytest.fixture
def engine():
    eng = create_engine(
        "sqlite:///:memory:",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(eng, tables=[ProxyRow.__table__])
    yield eng
    eng.dispose()


@pytest.fixture
def pool(engine):
    return ProxyPool(engine, fail_threshold=5)


@pytest.fixture
def seed_proxies(engine):
    def _seed(urls: list[str], **overrides):
        with engine.begin() as conn:
            for u in urls:
                conn.execute(ProxyRow.__table__.insert().values(
                    url=u, status="active", note="",
                    **overrides,
                ))
        with engine.connect() as conn:
            from sqlalchemy import select
            rows = conn.execute(select(ProxyRow.id, ProxyRow.url)).all()
        return {r.url: r.id for r in rows}
    return _seed


@pytest.fixture(autouse=True)
def _reset_circuit_ramp():
    """避免 FR-17 ramp 单例污染限流器 sleep 计算"""
    circuit_console.reset_ramp()
    yield
    circuit_console.reset_ramp()


# ---------- ProxyPool：冷却触发与解除 ----------

def test_report_fail_below_cooldown_trigger_only_increments(pool, seed_proxies):
    ids = seed_proxies(["http://a:1"])
    pid = ids["http://a:1"]
    result = pool.report_fail(pid)
    assert result["fail_count"] == 1
    assert result["status"] == "active"
    assert pool.cooldown_remaining(pid) == 0.0


def test_report_fail_reaches_cooldown_trigger(pool, seed_proxies):
    ids = seed_proxies(["http://a:1"])
    pid = ids["http://a:1"]
    for _ in range(COOLDOWN_TRIGGER_FAILS):
        pool.report_fail(pid)
    remaining = pool.cooldown_remaining(pid)
    assert remaining > 0
    assert pool.get_proxy(pid)["status"] == "active"  # 未永久禁用


def test_report_fail_permanent_disable_at_threshold(pool, seed_proxies):
    ids = seed_proxies(["http://a:1"])
    pid = ids["http://a:1"]
    for _ in range(5):
        pool.report_fail(pid)
    assert pool.get_proxy(pid)["status"] == "disabled"
    # 永久禁用时冷却记录被清（不再需要冷却）
    assert pool.cooldown_remaining(pid) == 0.0


def test_report_success_clears_cooldown(pool, seed_proxies):
    ids = seed_proxies(["http://a:1"])
    pid = ids["http://a:1"]
    for _ in range(COOLDOWN_TRIGGER_FAILS):
        pool.report_fail(pid)
    assert pool.cooldown_remaining(pid) > 0
    pool.report_success(pid)
    assert pool.cooldown_remaining(pid) == 0.0
    assert pool.get_proxy(pid)["fail_count"] == 0


def test_cooldown_linear_amplification(pool, seed_proxies):
    ids = seed_proxies(["http://a:1"])
    pid = ids["http://a:1"]
    # 第 2 次失败 -> 60s；第 3 次 -> 120s
    pool.report_fail(pid)
    pool.report_fail(pid)
    r1 = pool.cooldown_remaining(pid)
    assert COOLDOWN_BASE_SEC * 0.5 <= r1 <= COOLDOWN_BASE_SEC * 1.5
    pool.report_fail(pid)
    r2 = pool.cooldown_remaining(pid)
    assert r2 > r1


# ---------- ProxyPool：轮换调度 ----------

def test_acquire_skips_cooled_proxy(pool, seed_proxies):
    ids = seed_proxies(["http://a:1", "http://b:2"])
    for _ in range(COOLDOWN_TRIGGER_FAILS):
        pool.report_fail(ids["http://a:1"])
    for _ in range(10):
        p = pool.acquire()
        assert p is not None
        assert p["url"] != "http://a:1"


def test_acquire_all_cooled_raises(pool, seed_proxies):
    ids = seed_proxies(["http://a:1", "http://b:2"])
    for pid in ids.values():
        for _ in range(COOLDOWN_TRIGGER_FAILS):
            pool.report_fail(pid)
    with pytest.raises(AllProxiesCooledDown):
        pool.acquire()


def test_acquire_with_fallback_direct(pool, seed_proxies):
    ids = seed_proxies(["http://a:1"])
    for _ in range(COOLDOWN_TRIGGER_FAILS):
        pool.report_fail(ids["http://a:1"])
    proxy, reason = pool.acquire_with_fallback(on_all_cooled="direct")
    assert proxy is None
    assert reason == "all_cooled"


def test_acquire_with_fallback_raise(pool, seed_proxies):
    ids = seed_proxies(["http://a:1"])
    for _ in range(COOLDOWN_TRIGGER_FAILS):
        pool.report_fail(ids["http://a:1"])
    with pytest.raises(AllProxiesCooledDown):
        pool.acquire_with_fallback(on_all_cooled="raise")


def test_acquire_empty_pool_returns_none(pool):
    assert pool.acquire() is None
    proxy, reason = pool.acquire_with_fallback()
    assert proxy is None
    assert reason == "empty"


def test_reset_cooldown_all(pool, seed_proxies):
    ids = seed_proxies(["http://a:1", "http://b:2"])
    for pid in ids.values():
        for _ in range(COOLDOWN_TRIGGER_FAILS):
            pool.report_fail(pid)
    assert len(pool.list_cooldowns()) == 2
    cleared = pool.reset_cooldown()
    assert cleared == 2
    assert pool.list_cooldowns() == {}


def test_weighted_rotation_prefers_fresh(pool, engine, seed_proxies):
    """last_used_at 越早（或 None）得分越高；60% 概率挑榜首。"""
    from sqlalchemy import update
    ids = seed_proxies(["http://old:1", "http://new:2"])
    # old 从未用过（last_used_at=NULL）→ 新鲜度最高
    # new 刚用过 → 新鲜度最低
    with engine.begin() as conn:
        conn.execute(
            update(ProxyRow).where(ProxyRow.id == ids["http://new:2"])
            .values(last_used_at=_utcnow())
        )
    picks = [pool.acquire()["url"] for _ in range(50)]
    old_count = picks.count("http://old:1")
    # 榜首策略 + 加权 → old 应显著多于 new
    assert old_count >= 20, f"old 应被显著偏好，实际 {old_count}/50"


def test_max_acquire_per_request_constant_exists():
    assert MAX_ACQUIRE_PER_REQUEST == 3


# ---------- DomainRateLimiter ----------

def test_hostname_from_url():
    assert domain_rate_limiter._hostname("https://goofish.com/a/b") == "goofish.com"
    assert domain_rate_limiter._hostname("http://user:pw@2.taobao.com:8080/x") == "2.taobao.com"
    assert domain_rate_limiter._hostname("Goofish.com") == "goofish.com"
    assert domain_rate_limiter._hostname("") == "*"


def test_limiter_first_call_passes_through():
    limiter = DomainRateLimiter(rules={"x.com": DomainRule(qps=1.0, jitter_ratio=0.0)})
    waited = limiter.acquire("https://x.com/a")
    assert waited < 0.5  # 首次窗口不 sleep（或极短）


def test_limiter_second_call_waits_approx_interval():
    limiter = DomainRateLimiter(rules={"x.com": DomainRule(qps=5.0, jitter_ratio=0.0)})
    limiter.acquire("x.com")
    t0 = time.monotonic()
    waited = limiter.acquire("x.com")
    actual = time.monotonic() - t0
    assert 0.15 <= actual <= 0.5
    assert waited >= 0.1


def test_limiter_independent_buckets():
    """不同 host 各自排队，互不阻塞"""
    limiter = DomainRateLimiter(rules={
        "a.com": DomainRule(qps=1.0, jitter_ratio=0.0),
        "b.com": DomainRule(qps=1.0, jitter_ratio=0.0),
    })
    limiter.acquire("a.com")
    t0 = time.monotonic()
    limiter.acquire("b.com")
    assert time.monotonic() - t0 < 0.5  # b.com 首次不该被 a.com 拖住


def test_limiter_max_queue_raises_busy():
    limiter = DomainRateLimiter(rules={"x.com": DomainRule(qps=0.1, jitter_ratio=0.0, max_queue=1)})
    # 手工把 in_flight 拉到 max_queue
    bucket = limiter._bucket("x.com")
    bucket.in_flight = 1
    with pytest.raises(DomainBusyError):
        limiter.acquire("x.com")


def test_limiter_block_false_raises_when_window_closed():
    limiter = DomainRateLimiter(rules={"x.com": DomainRule(qps=0.1, jitter_ratio=0.0)})
    limiter.acquire("x.com")  # 排一次把窗口推远
    with pytest.raises(DomainBusyError):
        limiter.acquire("x.com", block=False)


def test_limiter_respects_circuit_ramp_factor():
    """FR-17 熔断解除后进入降速期 → limiter 间隔线性放大"""
    limiter = DomainRateLimiter(rules={"x.com": DomainRule(qps=5.0, jitter_ratio=0.0)})
    limiter.acquire("x.com")
    circuit_console.start_ramp(seconds=60.0)  # factor ~0.3
    t0 = time.monotonic()
    limiter.acquire("x.com")
    slowed = time.monotonic() - t0
    assert slowed >= 0.15  # 0.2s base / 0.3 factor = 0.67s 上限，实测至少比全速久


def test_limiter_async_basic():
    limiter = DomainRateLimiter(rules={"x.com": DomainRule(qps=10.0, jitter_ratio=0.0)})

    async def _run():
        a = await limiter.acquire_async("x.com")
        b = await limiter.acquire_async("x.com")
        return a, b

    a, b = asyncio.run(_run())
    assert a < 0.5
    assert b >= 0.05


def test_limiter_stats_shape():
    limiter = DomainRateLimiter(rules={"x.com": DomainRule(qps=2.0)})
    limiter.acquire("x.com")
    st = limiter.stats()
    assert "x.com" in st
    assert st["x.com"]["qps"] == 2.0
    assert "next_in_sec" in st["x.com"]
    assert "in_flight" in st["x.com"]


def test_limiter_reset_clears_buckets():
    limiter = DomainRateLimiter(rules={"x.com": DomainRule(qps=1.0)})
    limiter.acquire("x.com")
    assert limiter.stats() != {}
    limiter.reset()
    assert limiter.stats() == {}


# ---------- REST 端点 ----------

@pytest.fixture
def app_with_container(engine, pool):
    app = FastAPI()

    class _C:
        def __init__(self):
            self.engine = engine
            self.proxy_pool = pool

    app.state.container = _C()
    from xianyu_hunter.web.routes import api_proxy_pool as route_mod
    app.include_router(route_mod.router)
    return app


def test_api_status(app_with_container):
    client = TestClient(app_with_container)
    r = client.get("/api/v3/proxy-pool/status")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert "stats" in body
    assert "cooldown_trigger_fails" in body["stats"]
    assert "available_for_acquire" in body["stats"]


def test_api_cooldowns_and_reset(app_with_container, pool, engine, seed_proxies):
    ids = seed_proxies(["http://a:1"])
    for _ in range(COOLDOWN_TRIGGER_FAILS):
        pool.report_fail(ids["http://a:1"])
    client = TestClient(app_with_container)
    r = client.get("/api/v3/proxy-pool/cooldowns")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 1
    assert body["items"][0]["proxy_id"] == ids["http://a:1"]
    assert body["items"][0]["remaining_sec"] > 0
    r2 = client.post("/api/v3/proxy-pool/cooldown/reset", json={})
    assert r2.status_code == 200
    assert r2.json()["cleared"] == 1
    assert client.get("/api/v3/proxy-pool/cooldowns").json()["count"] == 0


def test_api_limits_get_and_post(app_with_container):
    client = TestClient(app_with_container)
    r = client.get("/api/v3/proxy-pool/limits")
    assert r.status_code == 200
    body = r.json()
    assert "rules" in body and "buckets" in body
    # 热更新
    r2 = client.post("/api/v3/proxy-pool/limits", json={
        "host": "example.com", "qps": 3.5, "jitter_ratio": 0.1,
        "max_queue": 32, "description": "test",
    })
    assert r2.status_code == 200
    assert r2.json()["qps"] == 3.5
    # 校验：qps <= 0 应 422
    r3 = client.post("/api/v3/proxy-pool/limits", json={"host": "x", "qps": 0})
    assert r3.status_code == 422


def test_api_health_single_requires_id(app_with_container):
    client = TestClient(app_with_container)
    r = client.post("/api/v3/proxy-pool/health", json={"scope": "one"})
    assert r.status_code == 400
