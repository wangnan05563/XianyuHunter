"""FR-18 浏览器代理浏览接线测试（T06876）

验证 pick_proxy 协议真实接到浏览器出口：
- parse_proxy_url：Playwright proxy dict 拆分（凭据/无凭据/socks/非法）
- BrowserManager.apply_proxy：同出口 no-op、异出口重启、未启动只置位、CDP 跳过
- CollectorBase 接线：switch/sticky/nav_with_proxy_retry 成败上报与封顶
- _revive_page_if_dead：context 重启后死页自愈
- 导航点接线存在性（结构断言）
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from xianyu_hunter.infra.browser import parse_proxy_url
from xianyu_hunter.modules.collector._base import (
    CollectorBase, ProxyRetryExhausted,
)
from xianyu_hunter.modules.proxy_pool import MAX_ACQUIRE_PER_REQUEST


# ---------------- parse_proxy_url ----------------

def test_parse_proxy_url_with_credentials() -> None:
    out = parse_proxy_url("http://usr:pwd@1.2.3.4:8080")
    assert out == {"server": "http://1.2.3.4:8080",
                   "username": "usr", "password": "pwd"}


def test_parse_proxy_url_without_credentials() -> None:
    assert parse_proxy_url("http://1.2.3.4:8080") == {"server": "http://1.2.3.4:8080"}


def test_parse_proxy_url_socks5_keeps_scheme() -> None:
    assert parse_proxy_url("socks5://h.example:1080") == {"server": "socks5://h.example:1080"}


def test_parse_proxy_url_unknown_scheme_normalized_to_http() -> None:
    assert parse_proxy_url("ftp://h:21") == {"server": "http://h:21"}


def test_parse_proxy_url_unquotes_credentials() -> None:
    out = parse_proxy_url("http://u%40x:p%3A1@h:1")
    assert out["username"] == "u@x" and out["password"] == "p:1"


def test_parse_proxy_url_bare_hostport_gets_scheme() -> None:
    assert parse_proxy_url("1.2.3.4:8080") == {"server": "http://1.2.3.4:8080"}


def test_parse_proxy_url_invalid_returns_none() -> None:
    assert parse_proxy_url("") is None
    assert parse_proxy_url("   ") is None
    assert parse_proxy_url("http://") is None


# ---------------- BrowserManager.apply_proxy ----------------

def _manager(tmp_path, **kw):
    from xianyu_hunter.infra.browser import BrowserManager
    return BrowserManager(user_data_dir=tmp_path / "bd", **kw)


def test_apply_proxy_same_url_is_noop(tmp_path) -> None:
    bm = _manager(tmp_path)
    bm._runtime_proxy_url = "http://h:1"

    async def _start():  # 不应被调用
        raise AssertionError("同出口不应重启")

    async def _close():
        raise AssertionError("同出口不应关闭")

    bm.start = _start
    bm.close = _close
    assert asyncio.run(bm.apply_proxy("http://h:1")) is False


def test_apply_proxy_not_started_only_sets_state(tmp_path) -> None:
    bm = _manager(tmp_path)
    started = []

    async def _start():
        started.append(1)

    bm.start = _start
    # _browser is None：只置位，等下次 start 带上，不算重启
    assert asyncio.run(bm.apply_proxy("http://u:p@h:1")) is True
    assert started == []
    assert bm._runtime_proxy_url == "http://u:p@h:1"
    assert bm._runtime_proxy == {"server": "http://h:1",
                                 "username": "u", "password": "p"}


def test_apply_proxy_restart_switch_and_back_to_direct(tmp_path) -> None:
    bm = _manager(tmp_path)
    bm._browser = object()  # 模拟已启动
    restarts = []

    async def _close():
        restarts.append("close")

    async def _start():
        restarts.append("start")

    bm.close = _close
    bm.start = _start
    assert asyncio.run(bm.apply_proxy("http://h:1")) is True
    assert restarts == ["close", "start"]
    assert bm._runtime_proxy == parse_proxy_url("http://h:1")
    # 切回直连：_runtime_proxy None + 空串 url
    restarts.clear()
    assert asyncio.run(bm.apply_proxy(None)) is True
    assert bm._runtime_proxy_url == "" and bm._runtime_proxy is None


def test_apply_proxy_close_error_still_restarts(tmp_path) -> None:
    bm = _manager(tmp_path)
    bm._browser = object()
    started = []

    async def _close():
        raise RuntimeError("close boom")

    async def _start():
        started.append(1)

    bm.close = _close
    bm.start = _start
    assert asyncio.run(bm.apply_proxy("http://h:2")) is True
    assert started == [1]


def test_apply_proxy_cdp_mode_skips_restart(tmp_path) -> None:
    bm = _manager(tmp_path, use_cdp=True)
    bm._browser = object()

    async def _close():
        raise AssertionError("CDP 模式不得重启")

    bm.close = _close
    assert asyncio.run(bm.apply_proxy("http://h:1")) is False


def test_proxy_label_never_leaks_credentials(tmp_path) -> None:
    bm = _manager(tmp_path)
    bm._runtime_proxy_url = "http://secret_user:secret_pass@proxy.example:8080"
    label = bm._proxy_label()
    assert "proxy.example" in label
    assert "secret_user" not in label and "secret_pass" not in label


# ---------------- CollectorBase 浏览器接线 ----------------

class FakePool:
    """脚本化代理池：按序吐出预设结果，支持 sticky 复核"""

    def __init__(self, proxies, cooled_ids=(), disabled_ids=()):
        self.proxies = list(proxies)
        self.acquire_calls = 0
        self.success_ids: list[int] = []
        self.fail_ids: list[int] = []
        self.cooled = set(cooled_ids)
        self.disabled = set(disabled_ids)

    def acquire_with_fallback(self, *, on_all_cooled="direct"):
        self.acquire_calls += 1
        if not self.proxies:
            return None, "empty"
        p = self.proxies.pop(0)
        if p == "ALL_COOLED":
            return None, "all_cooled"
        return p, "ok"

    def get_proxy_by_url(self, url):
        for p in [{"id": 1, "url": "http://p1:1", "status": "active"},
                  {"id": 2, "url": "http://p2:2", "status": "active"},
                  {"id": 3, "url": "http://p3:3", "status": "disabled"}]:
            if p["url"] == url:
                return p
        return None

    def cooldown_remaining(self, pid):
        return 30.0 if pid in self.cooled else 0.0

    def report_success(self, pid):
        self.success_ids.append(pid)

    def report_fail(self, pid):
        self.fail_ids.append(pid)


class FakeBrowser:
    def __init__(self, restart_on: list[str] | None = None, raise_on_apply=False):
        self.applied: list[str | None] = []
        self.restart_on = set(restart_on or [])
        self.raise_on_apply = raise_on_apply
        self.new_page_calls = 0

    async def apply_proxy(self, url):
        if self.raise_on_apply:
            raise RuntimeError("browser apply boom")
        self.applied.append(url)
        return url in self.restart_on

    async def new_page(self):
        self.new_page_calls += 1
        return FakePage(alive=True)


class FakePage:
    def __init__(self, alive=True):
        self.alive = alive
        self.goto_count = 0

    def is_closed(self):
        return not self.alive

    async def goto(self, url, **kw):
        self.goto_count += 1
        return "resp"


def _collector(pool=None, browser=None) -> CollectorBase:
    return CollectorBase(browser=browser, antidetect=None, proxy_pool=pool)


def test_switch_proxy_applies_and_tracks_state() -> None:
    pool = FakePool([{"id": 1, "url": "http://p1:1"}])
    browser = FakeBrowser()
    c = _collector(pool, browser)
    proxy, reason = asyncio.run(c.switch_proxy_for_request())
    assert reason == "ok" and proxy["id"] == 1
    assert browser.applied == ["http://p1:1"]
    assert c._active_proxy_id == 1
    assert c._sticky_proxy_url == "http://p1:1"


def test_switch_proxy_all_cooled_switches_browser_to_direct() -> None:
    pool = FakePool(["ALL_COOLED"])
    browser = FakeBrowser()
    c = _collector(pool, browser)
    proxy, reason = asyncio.run(c.switch_proxy_for_request())
    assert proxy is None and reason == "direct"
    assert browser.applied == [None]  # 空串归一为 None → 直连
    assert c._active_proxy_id is None


def test_switch_proxy_browser_failure_degrades_not_blocks() -> None:
    pool = FakePool([{"id": 1, "url": "http://p1:1"}])
    browser = FakeBrowser(raise_on_apply=True)
    c = _collector(pool, browser)
    proxy, reason = asyncio.run(c.switch_proxy_for_request())
    # 浏览器切换异常只降级沿用当前出口，协议仍按 pick 结果记账
    assert reason == "ok" and c._active_proxy_id == 1


def test_report_active_proxy_clears_sticky_on_fail() -> None:
    pool = FakePool([{"id": 1, "url": "http://p1:1"}])
    c = _collector(pool, FakeBrowser())
    asyncio.run(c.switch_proxy_for_request())
    c.report_active_proxy(False)
    assert pool.fail_ids == [1]
    assert c._active_proxy_id is None and c._sticky_proxy_url == ""
    # 直连态（无活动代理）上报静默
    c.report_active_proxy(True)
    assert pool.success_ids == []


def test_sticky_hit_skips_pool_acquire_and_apply() -> None:
    pool = FakePool([{"id": 9, "url": "http://p9:9"}])
    browser = FakeBrowser()
    c = _collector(pool, browser)
    c._sticky_proxy_url = "http://p1:1"
    proxy, reason = asyncio.run(c.ensure_proxy_sticky_or_switch())
    assert reason == "sticky" and proxy["id"] == 1
    assert c._active_proxy_id == 1
    assert pool.acquire_calls == 0 and browser.applied == []


@pytest.mark.parametrize("sticky_url,cooled", [
    ("http://p3:3", ()),        # 池中已禁用
    ("http://p2:2", (2,)),      # 池中冷却中
    ("http://unknown:9", ()),   # 池里查不到
    ("", ()),                   # 无粘性出口
])
def test_sticky_miss_falls_back_to_switch(sticky_url, cooled) -> None:
    pool = FakePool([{"id": 9, "url": "http://p9:9"}], cooled_ids=cooled)
    browser = FakeBrowser()
    c = _collector(pool, browser)
    c._sticky_proxy_url = sticky_url
    proxy, reason = asyncio.run(c.ensure_proxy_sticky_or_switch())
    assert reason == "ok" and proxy["id"] == 9
    assert pool.acquire_calls == 1


def test_nav_proxy_retry_success_reports_once() -> None:
    pool = FakePool([{"id": 1, "url": "http://p1:1"}])
    c = _collector(pool, FakeBrowser())

    async def _nav():
        return "ok"

    assert asyncio.run(c.nav_with_proxy_retry(_nav)) == "ok"
    assert pool.success_ids == [1] and pool.fail_ids == []


def test_nav_proxy_retry_switches_and_caps_at_max() -> None:
    ids = [1, 2, 3]
    pool = FakePool([{"id": i, "url": f"http://p{i}:{i}"} for i in ids])
    browser = FakeBrowser()
    c = _collector(pool, browser)

    async def _always_fail():
        raise RuntimeError("ERR_TUNNEL_CONNECTION_FAILED")

    with pytest.raises(RuntimeError, match="ERR_TUNNEL"):
        asyncio.run(c.nav_with_proxy_retry(_always_fail))
    # 失败逐次上报、封顶 MAX_ACQUIRE_PER_REQUEST 次，不无限重试
    assert pool.fail_ids == ids
    assert pool.acquire_calls == MAX_ACQUIRE_PER_REQUEST
    assert len(browser.applied) == MAX_ACQUIRE_PER_REQUEST


def test_nav_proxy_retry_direct_failure_not_retried() -> None:
    pool = FakePool(["ALL_COOLED"])
    browser = FakeBrowser()
    c = _collector(pool, browser)

    async def _fail():
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        asyncio.run(c.nav_with_proxy_retry(_fail))
    assert pool.acquire_calls == 1  # 直连无可换出口，失败即上抛
    assert pool.fail_ids == []


def test_nav_proxy_retry_sticky_first_reuses_then_switches() -> None:
    pool = FakePool([{"id": 2, "url": "http://p2:2"}])
    browser = FakeBrowser(restart_on=["http://p2:2"])
    c = _collector(pool, browser)
    c._sticky_proxy_url = "http://p1:1"
    state = {"n": 0}

    async def _nav():
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("proxy refused")
        return "ok"

    assert asyncio.run(c.nav_with_proxy_retry(_nav, sticky_first=True)) == "ok"
    assert pool.fail_ids == [1] and pool.success_ids == [2]
    # 首轮 sticky 命中未向池取；第二轮才 re-pick
    assert pool.acquire_calls == 1
    assert browser.applied == ["http://p2:2"]


def test_nav_proxy_retry_domain_busy_not_counted_as_proxy_fail() -> None:
    from xianyu_hunter.modules.domain_rate_limiter import DomainBusyError
    pool = FakePool([{"id": 1, "url": "http://p1:1"}])
    c = _collector(pool, FakeBrowser())

    async def _busy():
        raise DomainBusyError("queue full")

    with pytest.raises(DomainBusyError):
        asyncio.run(c.nav_with_proxy_retry(_busy))
    assert pool.fail_ids == [] and pool.success_ids == []


def test_revive_page_replaces_closed_and_passes_through() -> None:
    browser = FakeBrowser()
    c = _collector(None, browser)
    dead = FakePage(alive=False)
    revived = asyncio.run(c._revive_page_if_dead(dead))
    assert revived is not dead and browser.new_page_calls == 1
    alive = FakePage(alive=True)
    assert asyncio.run(c._revive_page_if_dead(alive)) is alive
    # 无 is_closed 的旧 fake 原样返回；None 原样返回
    class Legacy:
        pass
    legacy = Legacy()
    assert asyncio.run(c._revive_page_if_dead(legacy)) is legacy
    assert asyncio.run(c._revive_page_if_dead(None)) is None


# ---------------- 导航点接线（防回归结构断言） ----------------

ROOT = Path(__file__).parents[1]


def test_search_wired_begin_apply_and_report() -> None:
    src = (ROOT / "backend/xianyu_hunter/modules/collector/_search.py").read_text(encoding="utf-8")
    assert "await self.begin_and_apply_proxy()" in src
    assert "self.report_active_proxy(True)" in src
    assert "self.report_active_proxy(False)" in src


def test_detail_wired_nav_with_proxy_retry() -> None:
    src = (ROOT / "backend/xianyu_hunter/modules/collector/_detail.py").read_text(encoding="utf-8")
    assert src.count("nav_with_proxy_retry(_do_goto, sticky_first=True)") == 2
    assert src.count("_revive_page_if_dead(page)") == 2


def test_reinject_uses_cookie_runtime_sync() -> None:
    src = (ROOT / "backend/xianyu_hunter/modules/collector/_base.py").read_text(encoding="utf-8")
    assert "inject_cookie_store_to_browser" in src
