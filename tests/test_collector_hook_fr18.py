"""FR-18 collector hook 集成测试（T06868）

验证 CollectorBase 的每域限速与代理降级协议：
- _enforce_domain_limit 直通/排队异常上抛
- pick_proxy 四态（ok/direct/empty/no_pool）+ MAX_ACQUIRE_PER_REQUEST 封顶
- 导航点接线存在性（3 处）
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from xianyu_hunter.modules.collector._base import (
    CollectorBase, ProxyRetryExhausted,
)
from xianyu_hunter.modules.domain_rate_limiter import DomainBusyError
from xianyu_hunter.modules.proxy_pool import MAX_ACQUIRE_PER_REQUEST


class FakeLimiter:
    def __init__(self, busy=False):
        self.calls: list[str] = []
        self.busy = busy

    async def acquire_async(self, url):
        self.calls.append(url)
        if self.busy:
            raise DomainBusyError("queue full")
        return 0.0


class FakePool:
    def __init__(self, mode="ok"):
        self.mode = mode
        self.acquire_calls = 0
        self.success_ids: list[int] = []
        self.fail_ids: list[int] = []

    def acquire_with_fallback(self, *, on_all_cooled="direct"):
        self.acquire_calls += 1
        if self.mode == "ok":
            return {"id": 7, "url": "http://p:1"}, "ok"
        if self.mode == "all_cooled":
            return None, "all_cooled"
        return None, "empty"

    def report_success(self, pid):
        self.success_ids.append(pid)

    def report_fail(self, pid):
        self.fail_ids.append(pid)


def _collector(pool=None) -> CollectorBase:
    return CollectorBase(browser=None, antidetect=None, proxy_pool=pool)


# ---------------- 每域限速 ----------------

def test_enforce_domain_limit_passes_url(monkeypatch) -> None:
    fake = FakeLimiter()
    monkeypatch.setattr(
        "xianyu_hunter.modules.collector._base.get_default_limiter", lambda: fake)
    c = _collector()
    asyncio.run(c._enforce_domain_limit("https://2.taobao.com/search?q=x"))
    assert fake.calls == ["https://2.taobao.com/search?q=x"]


def test_enforce_domain_limit_busy_raises_not_swallowed(monkeypatch) -> None:
    fake = FakeLimiter(busy=True)
    monkeypatch.setattr(
        "xianyu_hunter.modules.collector._base.get_default_limiter", lambda: fake)
    c = _collector()
    with pytest.raises(DomainBusyError):
        asyncio.run(c._enforce_domain_limit("https://2.taobao.com/x"))


# ---------------- 代理降级协议 ----------------

def test_pick_proxy_no_pool() -> None:
    c = _collector(pool=None)
    assert c.pick_proxy() == (None, "no_pool")


def test_pick_proxy_ok() -> None:
    pool = FakePool("ok")
    c = _collector(pool=pool)
    proxy, reason = c.pick_proxy()
    assert reason == "ok" and proxy["id"] == 7
    assert pool.acquire_calls == 1


def test_pick_proxy_all_cooled_degrades_to_direct() -> None:
    pool = FakePool("all_cooled")
    c = _collector(pool=pool)
    assert c.pick_proxy() == (None, "direct")


def test_pick_proxy_empty() -> None:
    c = _collector(pool=FakePool("empty"))
    assert c.pick_proxy() == (None, "empty")


def test_pick_proxy_capped_at_max_per_request() -> None:
    pool = FakePool("ok")
    c = _collector(pool=pool)
    for _ in range(MAX_ACQUIRE_PER_REQUEST):
        c.pick_proxy()
    with pytest.raises(ProxyRetryExhausted):
        c.pick_proxy()
    assert pool.acquire_calls == MAX_ACQUIRE_PER_REQUEST  # 超限不再向池取


def test_begin_request_resets_attempt_window() -> None:
    pool = FakePool("ok")
    c = _collector(pool=pool)
    for _ in range(MAX_ACQUIRE_PER_REQUEST):
        c.pick_proxy()
    c.begin_request()
    proxy, reason = c.pick_proxy()
    assert reason == "ok" and proxy is not None


def test_report_proxy_outcome_routing() -> None:
    pool = FakePool("ok")
    c = _collector(pool=pool)
    c.report_proxy_outcome(7, ok=True)
    c.report_proxy_outcome(8, ok=False)
    assert pool.success_ids == [7] and pool.fail_ids == [8]
    # 无池时静默 noop（不抛）
    _collector().report_proxy_outcome(1, ok=False)


# ---------------- 导航点接线（防回归结构断言） ----------------

@pytest.mark.parametrize("rel,count", [
    ("backend/xianyu_hunter/modules/collector/_search.py", 1),
    ("backend/xianyu_hunter/modules/collector/_detail.py", 2),
])
def test_domain_limit_wired_at_navigation_points(rel: str, count: int) -> None:
    src = (Path(__file__).parents[1] / rel).read_text(encoding="utf-8")
    assert src.count("_enforce_domain_limit(") == count


def test_container_injects_proxy_pool() -> None:
    src = (Path(__file__).parents[1]
           / "backend/xianyu_hunter/container.py").read_text(encoding="utf-8")
    assert "collector.proxy_pool = ProxyPool(repo.engine)" in src
