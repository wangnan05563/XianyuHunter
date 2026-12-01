"""P1-2 代理 IP 池

策略：
- 轮询（Round-Robin）：按 last_used_at 升序选择最久未用的 active 代理
- 健康检查：异步检测代理可用性和延迟
- 失败计数：连续失败 N 次自动禁用代理

线程安全：所有操作通过 threading.Lock 保护。
"""
from __future__ import annotations

import random
import threading
import time
from typing import Any

import httpx
from loguru import logger
from sqlalchemy import select, update

from xianyu_hunter.infra.db_models import ProxyRow, _utcnow


# 连续失败阈值：超过此值自动禁用代理
DEFAULT_FAIL_THRESHOLD = 5
# 健康检查超时（秒）
HEALTH_CHECK_TIMEOUT = 10.0
# 健康检查目标 URL（轻量级公开接口）
HEALTH_CHECK_URL = "https://httpbin.org/ip"

# ---- FR-18 新增常量（T06795） ----
# 单次业务请求允许切换代理的最大次数（超过即放弃该请求，禁止无限重试）
MAX_ACQUIRE_PER_REQUEST = 3
# 连续失败 N 次但未达禁用阈值时，进入冷却（不永久 disabled、可自动复活）
COOLDOWN_TRIGGER_FAILS = 2
# 首次冷却秒数（后续按 fail_count 线性放大，封顶 COOLDOWN_MAX_SEC）
COOLDOWN_BASE_SEC = 60.0
COOLDOWN_MAX_SEC = 900.0


class AllProxiesCooledDown(RuntimeError):
    """FR-18 观测：池内所有 active 代理均在冷却期，acquire() 返回 None 走降级。"""


class ProxyPool:
    """代理 IP 池

    用法：
        pool = ProxyPool(engine)
        proxy = pool.acquire()  # 获取一个可用代理
        # 使用 proxy 发请求...
        if request_failed:
            pool.report_fail(proxy["id"])
        else:
            pool.report_success(proxy["id"])
    """

    def __init__(self, engine, fail_threshold: int = DEFAULT_FAIL_THRESHOLD) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        self._fail_threshold = fail_threshold
        # FR-18：内存冷却表（proxy_id -> 冷却截止 time.monotonic 时间戳）
        # 不落 ProxyRow 字段，避免额外迁移；进程重启即清零（可接受，与 FR-17 ramp 同族）
        self._cooldown_until: dict[int, float] = {}

    def _row_to_dict(self, row) -> dict[str, Any]:
        """将 ORM 行转为 dict"""
        return {
            "id": row.id,
            "url": row.url,
            "status": row.status,
            "last_used_at": row.last_used_at,
            "last_check_at": row.last_check_at,
            "use_count": row.use_count,
            "fail_count": row.fail_count,
            "latency_ms": row.latency_ms,
            "note": row.note,
        }

    def list_proxies(self, status: str | None = None) -> list[dict[str, Any]]:
        """列出所有代理"""
        with self._engine.connect() as conn:
            stmt = select(ProxyRow).order_by(ProxyRow.created_at.asc())
            if status:
                stmt = stmt.where(ProxyRow.status == status)
            rows = conn.execute(stmt).all()
            return [self._row_to_dict(r) for r in rows]

    def get_proxy(self, proxy_id: int) -> dict[str, Any] | None:
        """获取单个代理"""
        with self._engine.connect() as conn:
            row = conn.execute(
                select(ProxyRow).where(ProxyRow.id == proxy_id)
            ).first()
            return self._row_to_dict(row) if row else None

    def add_proxy(self, url: str, note: str | None = None) -> dict[str, Any]:
        """添加新代理

        url 格式：http://user:pass@host:port 或 http://host:port
        """
        # 简单 URL 格式校验
        if not url.startswith(("http://", "https://", "socks5://")):
            raise ValueError("代理 URL 必须以 http://、https:// 或 socks5:// 开头")

        with self._engine.begin() as conn:
            existing = conn.execute(
                select(ProxyRow.id).where(ProxyRow.url == url)
            ).first()
            if existing:
                raise ValueError(f"代理 {url} 已存在")
            conn.execute(ProxyRow.__table__.insert().values(
                url=url, status="active", note=note,
            ))
        logger.info(f"[P1-2] 添加代理: {url}")
        return self.get_proxy_by_url(url)

    def get_proxy_by_url(self, url: str) -> dict[str, Any] | None:
        """按 URL 获取代理"""
        with self._engine.connect() as conn:
            row = conn.execute(
                select(ProxyRow).where(ProxyRow.url == url)
            ).first()
            return self._row_to_dict(row) if row else None

    def update_proxy(self, proxy_id: int, **fields) -> dict[str, Any] | None:
        """更新代理字段"""
        allowed = {"url", "status", "note"}
        update_fields = {k: v for k, v in fields.items() if k in allowed}
        if not update_fields:
            return self.get_proxy(proxy_id)

        with self._engine.begin() as conn:
            conn.execute(
                update(ProxyRow).where(ProxyRow.id == proxy_id).values(**update_fields)
            )
        return self.get_proxy(proxy_id)

    def delete_proxy(self, proxy_id: int) -> bool:
        """删除代理"""
        with self._engine.begin() as conn:
            result = conn.execute(
                ProxyRow.__table__.delete().where(ProxyRow.id == proxy_id)
            )
            return (result.rowcount or 0) > 0

    def acquire(self) -> dict[str, Any] | None:
        """获取一个可用代理（FR-18 加权轮换 + 冷却过滤 + 随机抖动）

        策略升级：
        1. 排除 status!=active 与冷却期内的行；
        2. 综合得分 = 0.5*新鲜度(last_used_at 越早越高分) + 0.3*健康度(fail_count 越低越高分)
           + 0.2*低延迟(latency_ms 越小越高分)，得分区间 [0, 1]；
        3. 得分前 3 名内做 60% 概率挑榜首，其余按得分加权随机（保留 LRU 语义 + 抗指纹）；
        4. 若池空 → 返回 None，调用方走 acquire_with_fallback 判定降级；
        5. 全部命中冷却 → 抛 AllProxiesCooledDown，让 collector 决定退避还是直连。
        """
        with self._lock:
            now = time.monotonic()
            with self._engine.begin() as conn:
                rows = conn.execute(
                    select(ProxyRow)
                    .where(ProxyRow.status == "active")
                    .order_by(ProxyRow.id.asc())
                ).all()
            if not rows:
                return None
            available = [r for r in rows if self._cooldown_until.get(r.id, 0.0) <= now]
            if not available:
                raise AllProxiesCooledDown(
                    f"代理池 {len(rows)} 条全部处于冷却期（最长还剩 "
                    f"{max(self._cooldown_until.get(r.id, 0.0) - now for r in rows):.0f}s）"
                )
            # 归一化打分
            fresh = [(-r.last_used_at.timestamp() if r.last_used_at else 0.0) for r in available]
            fresh_min, fresh_max = min(fresh), max(fresh)
            fresh_span = (fresh_max - fresh_min) or 1.0

            def score(row) -> float:
                f_raw = -row.last_used_at.timestamp() if row.last_used_at else 0.0
                f_norm = (f_raw - fresh_min) / fresh_span
                fail_norm = 1.0 - min((row.fail_count or 0) / max(self._fail_threshold, 1), 1.0)
                lat = row.latency_ms
                lat_norm = 1.0 if lat is None else max(0.0, 1.0 - min(lat, 5000) / 5000.0)
                return 0.5 * f_norm + 0.3 * fail_norm + 0.2 * lat_norm

            scored = [(score(r), r) for r in available]
            # 稳定排序：得分降序，同分保留 id 升序（available 已按 id asc）
            scored.sort(key=lambda x: -x[0])
            top = scored[:3]
            # 严格胜出（top[0] 得分明显 > top[1]）才启用概率调度；否则退化为严格 LRU tie-break
            leader_gap = top[0][0] - (top[1][0] if len(top) > 1 else float("-inf"))
            if leader_gap < 1e-6:
                chosen = top[0]
            elif random.random() < 0.6:
                chosen = top[0]
            else:
                weights = [s + 1e-6 for s, _ in top]
                chosen = random.choices(top, weights=weights, k=1)[0]
            row = chosen[1]
            with self._engine.begin() as conn:
                conn.execute(
                    update(ProxyRow)
                    .where(ProxyRow.id == row.id)
                    .values(last_used_at=_utcnow(), use_count=ProxyRow.use_count + 1)
                )
            return self._row_to_dict(row)

    def acquire_with_fallback(
        self,
        *,
        on_all_cooled: str = "direct",
    ) -> tuple[dict[str, Any] | None, str]:
        """FR-18 降级入口：拿不到代理时按策略返回 (None, reason)，让 collector 决策

        on_all_cooled:
          - "direct"   : 全冷却 → 返回 (None, "all_cooled")，允许直连（记 warning 事件）
          - "raise"    : 全冷却 → 抛 AllProxiesCooledDown
        池为空（无 active 行）永远返回 (None, "empty")。
        """
        try:
            proxy = self.acquire()
        except AllProxiesCooledDown:
            if on_all_cooled == "raise":
                raise
            return None, "all_cooled"
        if proxy is None:
            return None, "empty"
        return proxy, "ok"

    def cooldown_remaining(self, proxy_id: int) -> float:
        """查询某代理剩余冷却秒数（0 表示无冷却）"""
        until = self._cooldown_until.get(proxy_id, 0.0)
        return max(0.0, until - time.monotonic())

    def list_cooldowns(self) -> dict[int, float]:
        """当前所有处于冷却期的代理及剩余秒数"""
        now = time.monotonic()
        return {pid: max(0.0, until - now) for pid, until in self._cooldown_until.items() if until > now}

    def reset_cooldown(self, proxy_id: int | None = None) -> int:
        """清除冷却（proxy_id=None 表示清全部）；返回清了几条"""
        with self._lock:
            if proxy_id is None:
                n = len(self._cooldown_until)
                self._cooldown_until.clear()
                return n
            return 1 if self._cooldown_until.pop(proxy_id, None) is not None else 0

    def report_success(self, proxy_id: int) -> None:
        """报告代理使用成功（重置失败计数 + 解除冷却）"""
        with self._lock:
            self._cooldown_until.pop(proxy_id, None)
        with self._engine.begin() as conn:
            conn.execute(
                update(ProxyRow)
                .where(ProxyRow.id == proxy_id)
                .values(fail_count=0)
            )

    def report_fail(self, proxy_id: int) -> dict[str, Any] | None:
        """报告代理使用失败（FR-18 三档处理）

        - fail_count < COOLDOWN_TRIGGER_FAILS : 仅累加
        - COOLDOWN_TRIGGER_FAILS <= fail_count < fail_threshold : 进入线性放大冷却
          （60 * (fail_count - 1) 秒，封顶 900 秒）
        - fail_count >= fail_threshold : 永久禁用（保留原语义）
        """
        with self._lock:
            with self._engine.begin() as conn:
                row = conn.execute(
                    select(ProxyRow.fail_count).where(ProxyRow.id == proxy_id)
                ).first()
                if not row:
                    return None
                new_fail = (row[0] or 0) + 1

                if new_fail >= self._fail_threshold:
                    conn.execute(
                        update(ProxyRow)
                        .where(ProxyRow.id == proxy_id)
                        .values(fail_count=new_fail, status="disabled")
                    )
                    self._cooldown_until.pop(proxy_id, None)
                    logger.warning(f"[FR-18] 代理 {proxy_id} 连续失败 {new_fail} 次，永久禁用")
                else:
                    conn.execute(
                        update(ProxyRow)
                        .where(ProxyRow.id == proxy_id)
                        .values(fail_count=new_fail)
                    )
                    if new_fail >= COOLDOWN_TRIGGER_FAILS:
                        duration = min(
                            COOLDOWN_BASE_SEC * (new_fail - COOLDOWN_TRIGGER_FAILS + 1),
                            COOLDOWN_MAX_SEC,
                        )
                        self._cooldown_until[proxy_id] = time.monotonic() + duration
                        logger.info(
                            f"[FR-18] 代理 {proxy_id} 失败 {new_fail} 次，冷却 {duration:.0f}s"
                        )
            # 事务外读取快照（get_proxy 独立开连接）
        return self.get_proxy(proxy_id)

    def check_proxy(self, proxy_id: int) -> dict[str, Any]:
        """健康检查单个代理

        通过 httpx 经代理访问 httpbin.org/ip 检测可用性和延迟。
        """
        proxy = self.get_proxy(proxy_id)
        if not proxy:
            raise ValueError(f"代理 {proxy_id} 不存在")

        url = proxy["url"]
        start = time.monotonic()
        try:
            with httpx.Client(proxy=url, timeout=HEALTH_CHECK_TIMEOUT) as client:
                resp = client.get(HEALTH_CHECK_URL)
                latency_ms = int((time.monotonic() - start) * 1000)
                ok = resp.status_code == 200
        except (httpx.HTTPError, OSError) as e:
            latency_ms = None
            ok = False
            logger.debug(f"[P1-2] 代理 {url} 健康检查失败: {e}")

        # 更新检查结果
        with self._engine.begin() as conn:
            if ok:
                conn.execute(
                    update(ProxyRow)
                    .where(ProxyRow.id == proxy_id)
                    .values(
                        last_check_at=_utcnow(),
                        latency_ms=latency_ms,
                        fail_count=0,
                        status="active",
                    )
                )
            else:
                conn.execute(
                    update(ProxyRow)
                    .where(ProxyRow.id == proxy_id)
                    .values(
                        last_check_at=_utcnow(),
                        fail_count=ProxyRow.fail_count + 1,
                    )
                )
                # 检查是否需要自动禁用
                updated = self.get_proxy(proxy_id)
                if updated and updated["fail_count"] >= self._fail_threshold:
                    with self._engine.begin() as conn:
                        conn.execute(
                            update(ProxyRow)
                            .where(ProxyRow.id == proxy_id)
                            .values(status="disabled")
                        )

        return {
            "proxy_id": proxy_id,
            "url": url,
            "healthy": ok,
            "latency_ms": latency_ms,
        }

    def check_all(self) -> list[dict[str, Any]]:
        """批量健康检查所有 active 代理"""
        proxies = self.list_proxies(status="active")
        results: list[dict[str, Any]] = []
        for p in proxies:
            try:
                result = self.check_proxy(p["id"])
                results.append(result)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"[P1-2] 代理 {p['id']} 检查异常: {e}")
                results.append({
                    "proxy_id": p["id"],
                    "url": p["url"],
                    "healthy": False,
                    "latency_ms": None,
                    "error": str(e),
                })
        return results

    def get_stats(self) -> dict[str, Any]:
        """获取代理池统计信息（FR-18 增补：冷却与轮换参数）"""
        with self._engine.connect() as conn:
            rows = conn.execute(select(ProxyRow)).all()
            total = len(rows)
            active = sum(1 for r in rows if r.status == "active")
            disabled = sum(1 for r in rows if r.status == "disabled")
            avg_latency = None
            latencies = [r.latency_ms for r in rows if r.latency_ms is not None]
            if latencies:
                avg_latency = round(sum(latencies) / len(latencies))
            now = time.monotonic()
            cooled = sum(1 for pid, until in self._cooldown_until.items() if until > now)
            return {
                "total": total,
                "active": active,
                "disabled": disabled,
                "cooled": cooled,
                "available_for_acquire": max(active - cooled, 0),
                "avg_latency_ms": avg_latency,
                "fail_threshold": self._fail_threshold,
                "cooldown_trigger_fails": COOLDOWN_TRIGGER_FAILS,
                "cooldown_base_sec": COOLDOWN_BASE_SEC,
                "cooldown_max_sec": COOLDOWN_MAX_SEC,
                "max_acquire_per_request": MAX_ACQUIRE_PER_REQUEST,
            }
