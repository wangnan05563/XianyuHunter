"""FR-18 每域 QPS 上限与随机抖动（T06795）

设计要点：
- **服务端强制**：采集入口必须调用 `acquire(host)`，未拿到令牌即阻塞；不允许 collector 侧
  自行 sleep 绕过（`acquire()` 内部持锁排队，跨协程安全通过 asyncio + threading 双锁）。
- **每域独立桶**：以 `urlsplit(host).hostname` 为主键；无配置的域名走 `default_qps`。
- **随机抖动**：在最小间隔上叠加 ±`jitter_ratio`（默认 0.3）的高斯抖动，打散同步请求脉冲。
- **禁无限重试**：本模块不做重试，只做排队；重试上限由 `ProxyPool.MAX_ACQUIRE_PER_REQUEST`
  与 collector 侧的 backoff 边界共同保证。
- **降级**：桶队列超过 `max_queue` 时抛 `DomainBusyError`，让 collector 立即切下一代理或
  按现有 `_api_auth_backoff_until` 退避；不会永久挂起。

与 T06794 熔断降速期协同：`acquire()` 内读取 `circuit_console.current_rate_factor()`，
若 <1.0 则把 interval 拉长（与 `AntiDetect.throttle` 保持口径一致）。
"""
from __future__ import annotations

import asyncio
import random
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

DEFAULT_QPS = 1.0
DEFAULT_JITTER_RATIO = 0.3
DEFAULT_MAX_QUEUE = 64


class DomainBusyError(RuntimeError):
    """域队列已满（防雪崩）——调用方应立刻切代理或退避，不得重试到无限。"""


@dataclass
class DomainRule:
    """单域名限流规则"""
    qps: float = DEFAULT_QPS
    jitter_ratio: float = DEFAULT_JITTER_RATIO
    max_queue: int = DEFAULT_MAX_QUEUE
    description: str = ""


@dataclass
class _DomainBucket:
    """运行时的一个域状态桶（内部）"""
    next_allowed_at: float = 0.0
    in_flight: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


def _hostname(url_or_host: str) -> str:
    """从 URL 或裸 host 抽出 hostname（小写、无端口）"""
    if "://" in url_or_host:
        netloc = urlsplit(url_or_host).netloc
    else:
        netloc = url_or_host
    host = netloc.split("@")[-1].split(":")[0]
    return host.lower().strip("/") or "*"


class DomainRateLimiter:
    """每域 QPS 限流器

    用法：
        limiter = DomainRateLimiter(rules={"goofish.com": DomainRule(qps=0.5)})
        limiter.acquire("https://2.taobao.com/xxx")     # 同步（阻塞到窗口）
        await limiter.acquire_async(" goofish.com ")     # 异步
    """

    def __init__(
        self,
        rules: dict[str, DomainRule] | None = None,
        default_rule: DomainRule | None = None,
    ) -> None:
        self._rules: dict[str, DomainRule] = dict(rules or {})
        self._default = default_rule or DomainRule(qps=DEFAULT_QPS)
        self._buckets: dict[str, _DomainBucket] = {}
        self._buckets_guard = threading.Lock()
        # 异步侧按 host 各挂一个 asyncio.Lock（首次 acquire_async 时创建）
        self._async_locks: dict[str, asyncio.Lock] = {}
        self._async_guard = threading.Lock()

    # ---- 规则管理 ----

    def set_rule(self, host: str, rule: DomainRule) -> None:
        self._rules[_hostname(host)] = rule

    def get_rule(self, host: str) -> DomainRule:
        return self._rules.get(_hostname(host), self._default)

    def list_rules(self) -> dict[str, dict]:
        return {
            h: {"qps": r.qps, "jitter_ratio": r.jitter_ratio,
                "max_queue": r.max_queue, "description": r.description}
            for h, r in self._rules.items()
        }

    def reset(self) -> None:
        """清空所有桶状态（用于测试与熔断恢复后重开窗口）"""
        with self._buckets_guard:
            self._buckets.clear()
        with self._async_guard:
            self._async_locks.clear()

    # ---- 核心排队 ----

    def _rate_factor(self) -> float:
        """读取 FR-17 熔断降速期比例，读失败按全速"""
        try:
            from xianyu_hunter.modules.circuit_console import current_rate_factor
            factor = current_rate_factor()
            return factor if 0.0 < factor <= 1.0 else 1.0
        except Exception:  # noqa: BLE001
            return 1.0

    def _next_sleep(self, host: str) -> tuple[_DomainBucket, DomainRule, float]:
        """同步路径：算出下一次放行时刻并返回需要 sleep 的秒数。

        调用方必须持有 bucket.lock。本函数把 next_allowed_at 前推。
        """
        rule = self.get_rule(host)
        factor = self._rate_factor()
        base_interval = 1.0 / max(rule.qps, 1e-6)
        if factor < 1.0:
            base_interval = base_interval / factor
        jitter = random.gauss(0, base_interval * rule.jitter_ratio / 2)
        now = time.monotonic()
        scheduled = max(now, self._peek_next(host)) + base_interval + jitter
        bucket = self._bucket(host)
        bucket.next_allowed_at = scheduled
        wait = max(0.0, scheduled - base_interval - jitter - now)
        # 首次窗口直接放行（wait=0），后续严格按间隔排队
        if bucket.in_flight == 0 and now >= self._peek_next(host) - base_interval * 2:
            wait = 0.0
        return bucket, rule, wait

    def _bucket(self, host: str) -> _DomainBucket:
        with self._buckets_guard:
            b = self._buckets.get(host)
            if b is None:
                b = _DomainBucket()
                self._buckets[host] = b
            return b

    def _peek_next(self, host: str) -> float:
        with self._buckets_guard:
            b = self._buckets.get(host)
            return b.next_allowed_at if b else 0.0

    def acquire(self, url_or_host: str, *, block: bool = True) -> float:
        """同步阻塞排队；返回实际 sleep 秒数。

        block=False 时若窗口未打开则立即抛 DomainBusyError（给需要快速失败的调用方）。
        """
        host = _hostname(url_or_host)
        bucket = self._bucket(host)
        rule = self.get_rule(host)
        with bucket.lock:
            if bucket.in_flight >= rule.max_queue:
                raise DomainBusyError(f"域 {host} 队列已满（{bucket.in_flight}/{rule.max_queue}）")
            bucket.in_flight += 1
            try:
                _, _, wait = self._next_sleep(host)
                if wait > 0:
                    if not block:
                        # 回滚：把 next_allowed_at 拉回来（保守：仅减 in_flight）
                        bucket.in_flight -= 1
                        raise DomainBusyError(f"域 {host} 窗口未打开，需等 {wait:.2f}s")
                    time.sleep(wait)
            finally:
                bucket.in_flight -= 1
            return wait

    async def acquire_async(self, url_or_host: str) -> float:
        """异步排队（sleep 期间不阻塞事件循环）"""
        host = _hostname(url_or_host)
        rule = self.get_rule(host)
        lock = self._async_lock_for(host)
        async with lock:
            bucket = self._bucket(host)
            if bucket.in_flight >= rule.max_queue:
                raise DomainBusyError(f"域 {host} 队列已满（{bucket.in_flight}/{rule.max_queue}）")
            with bucket.lock:
                bucket.in_flight += 1
                try:
                    _, _, wait = self._next_sleep(host)
                finally:
                    bucket.in_flight -= 1
            if wait > 0:
                await asyncio.sleep(wait)
            return wait

    def _async_lock_for(self, host: str) -> asyncio.Lock:
        with self._async_guard:
            lock = self._async_locks.get(host)
            if lock is None:
                lock = asyncio.Lock()
                self._async_locks[host] = lock
            return lock

    # ---- 观测 ----

    def stats(self) -> dict[str, dict]:
        """每域当前状态，供 /api/v3/proxy-pool/limits 面板展示"""
        out: dict[str, dict] = {}
        with self._buckets_guard:
            snapshot = list(self._buckets.items())
        for host, bucket in snapshot:
            rule = self.get_rule(host)
            remaining = max(0.0, bucket.next_allowed_at - time.monotonic())
            out[host] = {
                "qps": rule.qps,
                "jitter_ratio": rule.jitter_ratio,
                "max_queue": rule.max_queue,
                "next_in_sec": round(remaining, 3),
                "in_flight": bucket.in_flight,
            }
        return out


# ---- 内置默认规则（可被 container 覆盖）----

BUILTIN_RULES: dict[str, DomainRule] = {
    # 闲鱼主站搜索/详情/QPS 保守（NFR-08 合规：≤1 QPS）
    "goofish.com": DomainRule(qps=1.0, jitter_ratio=0.3, description="闲鱼主站（搜索/详情/买家）"),
    "2.taobao.com": DomainRule(qps=1.0, jitter_ratio=0.3, description="闲鱼 mtop API 兜底域"),
    # httpbin 类健康检查放宽
    "httpbin.org": DomainRule(qps=10.0, jitter_ratio=0.1, description="代理健康检查目标"),
}


_default_limiter: DomainRateLimiter | None = None


def get_default_limiter() -> DomainRateLimiter:
    """进程级单例，collector 与 API 层共享同一桶状态。"""
    global _default_limiter
    if _default_limiter is None:
        _default_limiter = DomainRateLimiter(rules=BUILTIN_RULES)
    return _default_limiter
