"""FR-18 代理健康池与限速控制 REST 入口（T06795）

- GET  /api/v3/proxy-pool/status         池状态（total/active/cooled/统计）
- GET  /api/v3/proxy-pool/cooldowns      当前冷却表（proxy_id -> 剩余秒）
- POST /api/v3/proxy-pool/cooldown/reset 清空冷却（可指定 proxy_id）
- POST /api/v3/proxy-pool/health         触发一次健康检查（all 或指定 id）
- GET  /api/v3/proxy-pool/limits         每域 QPS 规则与运行时桶状态
- POST /api/v3/proxy-pool/limits         热更新某域规则（qps/jitter_ratio/max_queue）

与 /api/proxies*（旧 CRUD，api_accounts_proxies.py）互补：本路由专管 FR-18 的
运行时健康池与限速策略；CRUD 走旧接口，不搬迁。
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from xianyu_hunter.modules.domain_rate_limiter import (
    DomainRule,
    DomainRateLimiter,
    get_default_limiter,
)
from xianyu_hunter.modules.proxy_pool import AllProxiesCooledDown, ProxyPool

router = APIRouter(prefix="/api/v3/proxy-pool", tags=["proxy-pool"])


def _resolve_pool(request: Request) -> ProxyPool:
    """从容器惰性拿 ProxyPool（与 api_circuit 同族写法，方便测试 monkeypatch）"""
    container = getattr(request.app.state, "container", None)
    if container is None:
        raise HTTPException(status_code=503, detail="container 未初始化")
    pool = getattr(container, "proxy_pool", None)
    if pool is None:
        # 兜底：从 engine 现场构造，不阻断（真实容器用 repo.engine，测试桩可能直接给 engine）
        try:
            engine = getattr(container, "engine", None) or container.repo.engine  # type: ignore[attr-defined]
            pool = ProxyPool(engine)
            container.proxy_pool = pool  # type: ignore[attr-defined]
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"proxy_pool 未就绪: {e}") from e
    return pool


def _resolve_limiter() -> DomainRateLimiter:
    return get_default_limiter()


# ---- status ----

@router.get("/status")
def status(request: Request) -> dict[str, Any]:
    pool = _resolve_pool(request)
    try:
        stats = pool.get_stats()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"读取代理池状态失败: {e}") from e
    return {"ok": True, "stats": stats, "probe": _probe_acquire(pool)}


def _probe_acquire(pool: ProxyPool) -> dict[str, Any]:
    """非侵入探测：走一次 acquire_with_fallback 判定当前是否可用，随后不 report
    （use_count 会 +1，属可接受的观测成本；测试环境 monkeypatch 掉）
    """
    try:
        proxy, reason = pool.acquire_with_fallback(on_all_cooled="direct")
        return {"available": proxy is not None, "reason": reason}
    except AllProxiesCooledDown as e:
        return {"available": False, "reason": "all_cooled", "detail": str(e)}


# ---- cooldown ----

@router.get("/cooldowns")
def cooldowns(request: Request) -> dict[str, Any]:
    pool = _resolve_pool(request)
    table = pool.list_cooldowns()
    return {
        "ok": True,
        "count": len(table),
        "items": [
            {"proxy_id": pid, "remaining_sec": round(remain, 1)}
            for pid, remain in sorted(table.items())
        ],
    }


class ResetCooldownRequest(BaseModel):
    proxy_id: int | None = Field(default=None, description="不传则清空全部冷却")


@router.post("/cooldown/reset")
def reset_cooldown(request: Request, body: ResetCooldownRequest) -> dict[str, Any]:
    pool = _resolve_pool(request)
    cleared = pool.reset_cooldown(body.proxy_id)
    return {"ok": True, "cleared": cleared}


# ---- health ----

class HealthRequest(BaseModel):
    scope: Literal["all", "one"] = "all"
    proxy_id: int | None = None


@router.post("/health")
def health(request: Request, body: HealthRequest) -> dict[str, Any]:
    pool = _resolve_pool(request)
    if body.scope == "one":
        if body.proxy_id is None:
            raise HTTPException(status_code=400, detail="scope=one 时 proxy_id 必填")
        try:
            result = pool.check_proxy(body.proxy_id)
        except ValueError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        return {"ok": True, "results": [result]}
    results = pool.check_all()
    return {"ok": True, "results": results, "count": len(results)}


# ---- limits ----

@router.get("/limits")
def limits(request: Request) -> dict[str, Any]:  # noqa: ARG001
    limiter = _resolve_limiter()
    return {
        "ok": True,
        "rules": limiter.list_rules(),
        "buckets": limiter.stats(),
    }


class UpdateLimitRequest(BaseModel):
    host: str = Field(min_length=1, max_length=128)
    qps: float = Field(gt=0.0, le=100.0)
    jitter_ratio: float = Field(ge=0.0, le=1.0, default=0.3)
    max_queue: int = Field(ge=1, le=1024, default=64)
    description: str = Field(default="", max_length=200)


@router.post("/limits")
def update_limit(body: UpdateLimitRequest) -> dict[str, Any]:
    limiter = _resolve_limiter()
    limiter.set_rule(body.host, DomainRule(
        qps=body.qps,
        jitter_ratio=body.jitter_ratio,
        max_queue=body.max_queue,
        description=body.description,
    ))
    return {"ok": True, "host": body.host, "qps": body.qps}
