"""FR-09 价格证据卡：可分享快照结论的白名单组装与 Markdown 渲染。

数据复用 PriceIntelligenceService.build()（已含市场基准/分位/可信度），
卡片仅输出显式白名单字段 —— 不含 Cookie、账号、地址等敏感信息（NFR-07），
并携带 goofish 来源链接与站内证据卡深链，保证可追溯。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from xianyu_hunter.domain.urls import build_item_url
from xianyu_hunter.modules.price_intelligence import PriceIntelligenceService

_SNAPSHOT_KEYS = ("price", "ts", "source", "source_label")


def _pick_snapshot(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    if snapshot is None:
        return None
    return {key: snapshot.get(key) for key in _SNAPSHOT_KEYS}


def _fmt_price(value: Any) -> str:
    return f"¥{value:.2f}" if isinstance(value, (int, float)) else "—"


def _fmt_pct(value: Any) -> str:
    return f"{value:.1f}%" if isinstance(value, (int, float)) else "—"


def _fmt_time(value: Any) -> str:
    return str(value).replace("T", " ")[:19] if value else "—"


def evidence_deep_link(item_id: str, task_id: str | None, days: int) -> str:
    params: list[tuple[str, str]] = []
    if task_id:
        params.append(("task", task_id))
    params.extend((("focus", item_id), ("days", str(days))))
    return f"/items?{'&'.join(f'{k}={v}' for k, v in params)}"


def render_markdown(card: dict[str, Any]) -> str:
    b = card["benchmark"]
    cur = card["current_price"]
    conf = b.get("confidence") or {}
    lines = [
        f"# 价格证据卡 · {card['title'] or card['item_id']}",
        "",
        f"- 当前采集价：{_fmt_price(cur.get('price'))}"
        f"（{cur.get('source_label') or '未知来源'}，快照时间 {_fmt_time(cur.get('ts'))}）",
        f"- 市场基准（{b.get('label')}）：中位 {_fmt_price(b.get('median_price'))}，"
        f"P25 {_fmt_price(b.get('p25_price'))} ~ P75 {_fmt_price(b.get('p75_price'))}",
        f"- 当前价所处分位：{_fmt_pct(b.get('current_percentile'))}"
        f"（相对中位 {_fmt_pct(b.get('current_vs_median_pct'))}）",
        f"- 样本量：{b.get('sample_count')} 个有效在售样本"
        f"（离群剔除 {b.get('excluded_count')} 个，回看 {b.get('window_days')} 天）",
        f"- 基准更新时间：{_fmt_time(b.get('updated_at'))}",
        f"- 可信度：{conf.get('label', '—')}（{conf.get('score', '—')}/100）"
        f"—— {conf.get('summary', '')}",
        "",
        f"- 商品来源：{card['sources']['item_url']}",
        f"- 证据卡深链：{card['sources']['evidence_link']}",
        "",
        f"> {b.get('note')}",
    ]
    if card.get("insufficient_reason"):
        lines.append(f"> ⚠ {card['insufficient_reason']}")
    lines.append("> 本卡片由本机采集快照生成，不含登录凭据、账号、收货地址等个人信息。")
    return "\n".join(lines)


class EvidenceCardService:
    def __init__(self, repo):
        self.repo = repo

    def build(
        self,
        item_id: str,
        *,
        days: int,
        user_id: str | None = None,
        task: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        intel = PriceIntelligenceService(self.repo).build(
            item_id, days=days, user_id=user_id, task=task
        )
        benchmark = intel.get("benchmark") or {}
        item = self.repo.get_item(item_id, user_id=user_id) or {}
        task_id = (task or {}).get("id")
        current_price = _pick_snapshot(intel.get("current_price")) or {
            "price": None, "ts": None, "source": None, "source_label": None,
        }
        card = {
            "item_id": item_id,
            "title": item.get("title"),
            "days": days,
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "price_type": intel["price_type"],
            "price_type_label": intel["price_type_label"],
            "current_price": current_price,
            "benchmark": {
                key: benchmark.get(key)
                for key in (
                    "tier", "label", "price_type", "window_days",
                    "sample_count", "excluded_count",
                    "median_price", "p25_price", "p75_price",
                    "current_percentile", "current_vs_median_pct",
                    "updated_at", "confidence", "outlier_rule", "note",
                )
            },
            "historical_low": _pick_snapshot(intel.get("historical_low")),
            "psychological_price": intel.get("psychological_price"),
            "sufficient": intel["sufficient"],
            "insufficient_reason": benchmark.get("insufficient_reason")
            or intel.get("insufficient_reason"),
            "sources": {
                "item_url": build_item_url(item_id),
                "evidence_link": evidence_deep_link(item_id, task_id, days),
                "data_origin": "local_snapshot",
            },
        }
        return {"card": card, "markdown": render_markdown(card)}
