"""Collector 基类：共享状态字段与初始化

将 Collector 的状态字段集中在此处，便于各 Mixin 通过 self 访问。
拆分目的：降低单文件复杂度，状态定义与业务方法分离便于维护。
"""
from __future__ import annotations

import asyncio
import time

from xianyu_hunter.domain.seller import SellerProfile
from xianyu_hunter.infra.browser import BrowserManager
from xianyu_hunter.infra.lru import LRUDict
from xianyu_hunter.infra.logger import get_logger
from xianyu_hunter.infra.selectors import SelectorRepo
from xianyu_hunter.modules.anti_detect import AntiDetect
from xianyu_hunter.modules.domain_rate_limiter import DomainBusyError, get_default_limiter
from xianyu_hunter.modules.proxy_pool import MAX_ACQUIRE_PER_REQUEST

logger = get_logger()


class ProxyRetryExhausted(RuntimeError):
    """FR-18：单请求切换代理次数超过 MAX_ACQUIRE_PER_REQUEST 上限，禁止无限重试"""


class CollectorBase:
    """Collector 共享状态基类

    所有 Mixin 通过继承此类获得 self.browser / self.ad / self.selectors 等状态。
    不包含业务方法，仅负责状态初始化。
    """

    API_AUTH_BACKOFF_SECONDS = 300.0

    def __init__(
        self,
        browser: BrowserManager,
        antidetect: AntiDetect,
        selectors: type[SelectorRepo] = SelectorRepo,
        browser_lock: asyncio.Lock | None = None,
        proxy_pool=None,
    ):
        self.browser = browser
        self.ad = antidetect
        self.selectors = selectors
        # FR-18：可选代理池（未注入时 pick_proxy 返回 no_pool，调用方直连）
        self.proxy_pool = proxy_pool
        self._proxy_attempts = 0
        # FR-18（T06876）：当前浏览器出口正在使用的代理 id（成功/失败上报的目标）
        self._active_proxy_id: int | None = None
        # 浏览器当前真实生效的代理 URL（""=直连）。条目级请求据此粘用出口，
        # 避免每个 detail 都 pick 到不同代理 → 每条都重启 context（代价实测不可接受）
        self._sticky_proxy_url: str = ""
        # 浏览器互斥锁：防止 Worker 搜索与 live 端点并发操作浏览器
        # 由 container 注入，Worker 和 live 端点共享同一把锁
        self._browser_lock = browser_lock
        # 卖家昵称缓存：seller_id -> nick
        # 搜索 API 响应中可能包含昵称，但 ItemSummary 领域模型不存储此字段，
        # 这里暂存供 live_search 组装 seller 数据时使用
        # LRUDict 防止长跑进程累积过多卖家昵称，未命中时回退到 ItemSummary 字段
        self._seller_nicks: LRUDict[str, str] = LRUDict(maxsize=2000)
        # 卖家画像降级缓存：seller_id -> SellerProfile
        # 避免同一卖家的多个商品重复计算降级结果（提升性能）
        # LRU 驱逐后会重新执行 seller_profile_fallback，性能损失但无正确性问题
        self._seller_profile_cache: LRUDict[str, SellerProfile] = LRUDict(maxsize=2000)
        # _m_h5_tk 上次刷新时间戳（monotonic），避免每次搜索都刷新
        # token TTL=1h，45 分钟刷新一次留 15 分钟安全余量
        self._last_m5tk_refresh: float = 0.0
        # 上次搜索是否会话失效（RGV587_ERROR）
        # Worker 检测到此标志后自动暂停，避免无效搜索持续占用 browser_lock
        self.last_session_invalid: bool = False
        # 上次搜索是否捕获到 API 响应但解析为 0 个商品（可能是登录墙/会话过期）
        # 供 live_links 端点判断是否需要提示用户重新登录
        self._last_api_captured: bool = False
        self._api_auth_backoff_until: float = 0.0
        # 上次 detail() 返回 None 的具体原因（枚举字符串）
        # 为什么需要：collection_service 抛错时根据 reason 区分 401/429/502/503，
        # 避免所有失败都归为 502 让用户无法判断是该重试、该重登录还是该等待
        # 取值：page_closed/http_status_error/home_title_redirect/login_redirect/
        #       verify_redirect/title_extraction_failed/price_extraction_failed/
        #       redirected_away_from_item/target_closed_exception/unknown_exception
        self.last_detail_failure_reason: str = ""

    # ============== _m_h5_tk 刷新时间戳的公共访问接口 ==============
    # 为什么需要封装：_last_m5tk_refresh 是私有属性，但 web 路由层
    # （api_task_links.py）需要读写它来协调"补注入身份 Cookie 后强制刷新 token"。
    # 直接读写私有属性破坏封装性，且若内部重命名会静默失效。封装为公共方法
    # 让 web 层只依赖稳定的接口而非实现细节。

    def force_refresh_m5tk_next(self) -> None:
        """标记下次搜索强制刷新 _m_h5_tk token

        通过将 _last_m5tk_refresh 置为 0.0，使 _ensure_fresh_m5tk 的
        elapsed 判断（time.monotonic() - 0.0 = 巨大值 > 2700s）必然触发刷新。
        """
        self._last_m5tk_refresh = 0.0

    def should_reset_m5tk(self, threshold: float = 300.0) -> bool:
        """判断是否需要重置 token 刷新时间戳

        Args:
            threshold: 距上次刷新超过此秒数则返回 True（默认 5 分钟）

        为什么默认 5 分钟：覆盖 Worker 浏览器启动时的匿名 token 场景
        （启动后 5 分钟内首次实时搜索会触发刷新），同时避免短时间连续
        实时搜索反复刷新（每次约 4s 主页导航）。
        """
        return (time.monotonic() - self._last_m5tk_refresh) > threshold

    # ============== FR-18 每域限速 + 代理降级协议（T06868） ==============

    async def _enforce_domain_limit(self, url: str) -> None:
        """对外导航/请求前的服务端每域 QPS 强制排队。

        DomainBusyError（队列满）原样上抛，由调用方按既有失败路径处理，
        不得静默吞掉——静默等于绕过 QPS 门禁。
        """
        await get_default_limiter().acquire_async(url)

    def begin_request(self) -> None:
        """开始一次业务请求：重置代理切换计数（MAX_ACQUIRE_PER_REQUEST 的窗口起点）"""
        self._proxy_attempts = 0

    def pick_proxy(self) -> tuple[dict | None, str]:
        """为当前请求选一个代理，带降级语义与重试封顶。

        返回 (proxy, reason)：
        - (proxy, "ok")            正常拿到
        - (None, "direct")         全冷却 → 允许直连（调用方记 warning）
        - (None, "empty")          池内无 active 代理
        - (None, "no_pool")        collector 未注入代理池
        raise ProxyRetryExhausted  本请求已切换 MAX_ACQUIRE_PER_REQUEST 次，禁止无限重试
        """
        if self.proxy_pool is None:
            return None, "no_pool"
        if self._proxy_attempts >= MAX_ACQUIRE_PER_REQUEST:
            raise ProxyRetryExhausted(
                f"单请求代理切换已达上限 {MAX_ACQUIRE_PER_REQUEST} 次，放弃重试"
            )
        self._proxy_attempts += 1
        proxy, reason = self.proxy_pool.acquire_with_fallback(on_all_cooled="direct")
        if reason == "all_cooled":
            return None, "direct"
        if proxy is None:
            return None, "empty"
        return proxy, "ok"

    def report_proxy_outcome(self, proxy_id: int, ok: bool) -> None:
        """上报本次请求所用代理成败（失败进入冷却/禁用阶梯）"""
        if self.proxy_pool is None:
            return
        if ok:
            self.proxy_pool.report_success(proxy_id)
        else:
            self.proxy_pool.report_fail(proxy_id)

    # ============== FR-18 浏览器代理接线（T06876） ==============
    # pick_proxy 协议（T06868）此前零消费：collector 是 Playwright 链路，
    # 代理只能在 context 级生效。以下方法把 pick 结果接到 BrowserManager.apply_proxy，
    # 并在 context 重启后走 CookieStore 现有注入链恢复会话。

    async def switch_proxy_for_request(self) -> tuple[dict | None, str]:
        """pick 一个代理并真实接到浏览器出口。返回 (proxy, reason)（语义同 pick_proxy）。

        direct/empty/no_pool 时目标出口为直连；浏览器侧切换失败（重启异常等）
        只降级为「沿用当前出口」，不阻断抓取——协议成败仍按 pick 结果上报代理池。
        """
        proxy, reason = self.pick_proxy()
        target = (proxy or {}).get("url", "") if proxy else ""
        if reason == "direct":
            logger.warning("FR-18: 代理池全部冷却，本请求降级直连（warning 事件已记）")
        restarted = False
        apply = getattr(self.browser, "apply_proxy", None)
        if callable(apply):
            try:
                restarted = await apply(target or None)
            except Exception as e:
                logger.warning(f"FR-18: 浏览器代理切换失败（目标 {'直连' if not target else target.split('@')[-1]}）: {e}，沿用当前浏览器出口")
        if restarted:
            await self._reinject_cookies_after_proxy_restart()
        self._active_proxy_id = (proxy or {}).get("id") if proxy else None
        self._sticky_proxy_url = target if proxy else ""
        return proxy, reason

    async def begin_and_apply_proxy(self) -> tuple[dict | None, str]:
        """begin_request + switch_proxy_for_request 的组合入口（每业务请求一次）"""
        self.begin_request()
        return await self.switch_proxy_for_request()

    async def _reinject_cookies_after_proxy_restart(self) -> None:
        """代理切换重启 context 后重放 CookieStore（复用 login_orchestrator 注入链）"""
        try:
            from xianyu_hunter.web.services.cookie_runtime_sync import (
                inject_cookie_store_to_browser,
            )
            await inject_cookie_store_to_browser(self.browser, log_prefix="FR-18 代理切换")
        except Exception as e:
            logger.warning(f"FR-18: 代理切换后 Cookie 重注入失败（可能需要重新登录）: {e}")

    def report_active_proxy(self, ok: bool) -> None:
        """把本次请求成败记到当前出口所用代理；无活动代理（直连）时静默"""
        if self._active_proxy_id is not None:
            self.report_proxy_outcome(self._active_proxy_id, ok)
            self._active_proxy_id = None
        if not ok:
            # 失败出口不再粘用：下一请求重新 pick（冷却/禁用阶梯由池决定）
            self._sticky_proxy_url = ""

    async def ensure_proxy_sticky_or_switch(self) -> tuple[dict | None, str]:
        """条目级请求（detail/seller）的代理入口：粘用当前出口，池判坏才换。

        launch_persistent_context 换代理必须重启 context（秒级代价 + 页面失效），
        每个条目都轮换会拖垮抓取吞吐——故仅当池内该代理被禁用/进入冷却时才重 pick。
        reason="sticky" 表示沿用现出口，未发生任何重启。
        """
        self.begin_request()
        cur = self._sticky_proxy_url
        if cur and self.proxy_pool is not None:
            try:
                p = self.proxy_pool.get_proxy_by_url(cur)
                cooled = self.proxy_pool.cooldown_remaining(p["id"]) if p else 0.0
                if p is not None and p.get("status") == "active" and cooled <= 0:
                    self._active_proxy_id = p["id"]
                    return p, "sticky"
            except Exception as e:
                logger.debug(f"FR-18: 粘性代理复核失败（按换出口处理）: {e}")
        return await self.switch_proxy_for_request()

    async def _revive_page_if_dead(self, page):
        """context 因代理切换重启后，旧 page 必死——就地重建替换。

        仅当 page 明确 is_closed() 才换（mock/旧版 fake 无该方法时原样返回），
        调用方负责把返回值赋回自己的 page 变量。
        """
        if page is not None:
            is_closed = getattr(page, "is_closed", None)
            if callable(is_closed):
                try:
                    dead = bool(is_closed())
                except Exception:
                    dead = False
                if dead:
                    try:
                        return await self.browser.new_page()
                    except Exception as e:
                        logger.warning(f"FR-18: 死页重建失败，沿用原 page 引用: {e}")
        return page

    async def _pick_nav_proxy(self, sticky_first: bool):
        """为一次尝试挑选代理。"""
        if sticky_first:
            proxy, _reason = await self.ensure_proxy_sticky_or_switch()
        else:
            proxy, _reason = await self.switch_proxy_for_request()
        return proxy

    async def _run_nav_attempt(self, do_nav, proxy) -> tuple[bool, object, Exception | None]:
        """执行单次导航并上报代理结果；代理失败返回 (False, None, exc)，直连失败直接抛出。"""
        try:
            out = await do_nav()
        except DomainBusyError:
            raise  # 限速队列满属上层语义，不算代理失败
        except Exception as e:
            self.report_active_proxy(False)
            if proxy is None:
                raise
            logger.warning(
                f"FR-18: 代理 {proxy.get('id')} 请求失败（{type(e).__name__}: "
                f"{str(e)[:120]}），切换代理重试（≤{MAX_ACQUIRE_PER_REQUEST} 次）"
            )
            return False, None, e
        self.report_active_proxy(True)
        return True, out, None

    async def nav_with_proxy_retry(self, do_nav, *, begin: bool = True, sticky_first: bool = False):
        """按 FR-18 协议执行一次浏览器导航/请求，代理失败自动换代理重试。

        循环：pick → apply → do_nav()；代理失败 report(False) 后重新 pick
        （MAX_ACQUIRE_PER_REQUEST 封顶自然生效，耗尽时抛原始异常）。
        直连态失败不重试（没有可更换的出口）。do_nav 需为无参协程函数。
        sticky_first=True 时首次尝试优先粘用当前出口（条目级请求），
        池判坏才换；后续重试轮次一律重新 pick。
        """
        if begin:
            self.begin_request()
        last_exc: Exception | None = None
        first = True
        while True:
            try:
                proxy = await self._pick_nav_proxy(sticky_first and first)
            except ProxyRetryExhausted as e:
                if last_exc is not None:
                    raise last_exc from e
                raise
            first = False
            ok, out, exc = await self._run_nav_attempt(do_nav, proxy)
            if ok:
                return out
            last_exc = exc
