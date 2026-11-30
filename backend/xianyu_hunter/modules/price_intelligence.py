from __future__ import annotations

from datetime import datetime
from typing import Any

from xianyu_hunter.infra.repository import Repository
from xianyu_hunter.modules.market_benchmark import MarketBenchmarkService

SOURCE_LABELS = {
    "collect": "采集",
    "live_search": "实时搜索",
    "detail": "详情采集",
}
MIN_CHART_SAMPLES = 2


def _iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _source_label(source: str | None) -> str:
    return SOURCE_LABELS.get(source or "", source or "未知来源")


def _snapshot(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    source = row.get("source")
    return {
        "id": row.get("id"),
        "ts": _iso(row.get("captured_at")),
        "price": float(row["price"]),
        "source": source,
        "source_label": _source_label(source),
    }


class PriceIntelligenceService:
    def __init__(self, repo: Repository):
        self.repo = repo

    def build(
        self,
        item_id: str,
        *,
        days: int,
        user_id: str | None = None,
        task: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if days not in (7, 30, 90):
            raise ValueError("days 仅支持 7/30/90")
        rows = self.repo.list_price_history(item_id, days=days, user_id=user_id)
        bounds = self.repo.get_price_bounds(item_id, user_id=user_id)
        points = [point for row in rows if (point := _snapshot(row)) is not None]
        sufficient = len(points) >= MIN_CHART_SAMPLES
        range_low = min(points, key=lambda point: point["price"]) if sufficient else None
        historical_low = (
            _snapshot(bounds.get("lowest")) if bounds.get("count", 0) >= MIN_CHART_SAMPLES else None
        )
        drops = self._drop_points(points) if sufficient else []

        psychological_price = None
        if task is not None:
            raw_price = task.get("max_price")
            if isinstance(raw_price, (int, float)) and raw_price > 0:
                psychological_price = float(raw_price)

        if sufficient:
            insufficient_reason = None
        elif not points:
            insufficient_reason = "样本不足：当前区间暂无采集样本，暂不展示价格走势与区间最低结论。"
        else:
            insufficient_reason = (
                f"样本不足：当前区间仅有 {len(points)} 个采集点，暂不展示价格走势与区间最低结论。"
            )

        current_price = _snapshot(bounds.get("latest"))
        benchmark = MarketBenchmarkService(self.repo).build(
            item_id,
            days=days,
            user_id=user_id,
            task=task,
            current_price=current_price["price"] if current_price else None,
        )

        return {
            "item_id": item_id,
            "days": days,
            "price_type": "listing",
            "price_type_label": "采集价（在售价）",
            "sample_count": len(points),
            "total_sample_count": bounds.get("count", 0),
            "sufficient": sufficient,
            "insufficient_reason": insufficient_reason,
            "current_price": current_price,
            "range_low": range_low,
            "historical_low": historical_low,
            "psychological_price": psychological_price,
            "psychological_price_source": "task.max_price" if psychological_price is not None else None,
            "points": points,
            "drops": drops,
            "benchmark": benchmark,
        }

    @staticmethod
    def _drop_points(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
        drops = []
        for previous, current in zip(points, points[1:]):
            if current["price"] >= previous["price"]:
                continue
            drop_amount = previous["price"] - current["price"]
            drops.append({
                "ts": current["ts"],
                "previous_price": previous["price"],
                "price": current["price"],
                "drop_amount": round(drop_amount, 2),
                "drop_pct": round(drop_amount / previous["price"], 4),
                "source": current["source"],
                "source_label": current["source_label"],
            })
        return drops
