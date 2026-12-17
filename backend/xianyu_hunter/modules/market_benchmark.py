from __future__ import annotations

import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any

from xianyu_hunter.infra.repository import Repository

MIN_MARKET_SAMPLES = 5
IQR_MULTIPLIER = 1.5
SAME_TASK_MIN_SIMILARITY = 0.58
SIMILAR_CONFIG_MIN_SIMILARITY = 0.72


def _iso(value: datetime | str | None) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, datetime) else str(value)


def _normalize_title(value: str | None) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\u4e00-\u9fff]+", " ", (value or "").lower())).strip()


def _signature_tokens(value: str) -> set[str]:
    return {
        token for token in re.findall(r"[a-z0-9][a-z0-9+./-]*", value)
        if any(char.isdigit() for char in token) or len(token) >= 4
    }


def _percentile(sorted_values: list[float], ratio: float) -> float:
    position = (len(sorted_values) - 1) * ratio
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def _match_sample(
    current_title: str,
    current_task_id: str | None,
    task_keyword: str | None,
    sample: dict[str, Any],
) -> dict[str, Any] | None:
    current = _normalize_title(current_title)
    candidate = _normalize_title(sample.get("title"))
    if not current or not candidate:
        return None

    similarity = SequenceMatcher(None, current, candidate).ratio()
    same_task = bool(current_task_id and sample.get("task_id") == current_task_id)
    keyword = _normalize_title(task_keyword)
    keyword_match = bool(keyword and keyword in candidate)
    shared_signature = bool(_signature_tokens(current) & _signature_tokens(candidate))

    if same_task and similarity >= SAME_TASK_MIN_SIMILARITY:
        mode = "same_task"
    elif similarity >= SIMILAR_CONFIG_MIN_SIMILARITY and (shared_signature or keyword_match):
        mode = "similar_config"
    elif current == candidate:
        mode = "same_title"
    else:
        return None

    return {
        "mode": mode,
        "similarity": round(similarity, 4),
        "shared_signature": sorted(_signature_tokens(current) & _signature_tokens(candidate)),
    }


def _confidence(
    sample_count: int,
    updated_at: datetime | None,
    match_modes: set[str],
    now: datetime,
) -> dict[str, Any]:
    sample_points = min(45, sample_count * 2)
    if updated_at is None:
        age_days = None
        freshness_points = 0
    else:
        age_days = max(0.0, (now - updated_at).total_seconds() / 86_400)
        if age_days <= 7:
            freshness_points = 25
        elif age_days <= 30:
            freshness_points = 20
        else:
            freshness_points = 10
    if match_modes & {"same_task", "same_title"}:
        match_points = 20
    elif match_modes:
        match_points = 12
    else:
        match_points = 0
    score = min(100, sample_points + freshness_points + match_points)
    if sample_count < MIN_MARKET_SAMPLES:
        score = min(score, 49)
    if score >= 75:
        label = "高"
    elif score >= 50:
        label = "中"
    else:
        label = "低"
    return {
        "score": score,
        "label": label,
        "summary": f"{label}可信度（{score}/100）",
        "factors": [
            {
                "label": "样本量",
                "points": sample_points,
                "max_points": 45,
                "detail": f"{sample_count} 个有效在售样本，每个样本最多 2 分",
            },
            {
                "label": "新鲜度",
                "points": freshness_points,
                "max_points": 25,
                "detail": "7 天内 25 分，30 天内 20 分，更早 10 分" if age_days is not None else "无有效样本时间",
            },
            {
                "label": "匹配强度",
                "points": match_points,
                "max_points": 20,
                "detail": "同任务或同标题 20 分，相近配置 12 分",
            },
        ],
    }


def _exclude_invalid_price(sample: dict[str, Any]) -> dict[str, Any]:
    return {
        "item_id": sample["item_id"], "title": sample["title"],
        "price": sample["price"], "captured_at": _iso(sample["captured_at"]),
        "reason": "无效在售价：价格必须大于 0",
    }


def _iqr_outlier_reason(sample: dict[str, Any], lower_bound: float, upper_bound: float) -> str | None:
    price = sample["price"]
    if price < lower_bound:
        return f"低于 IQR 下界 {lower_bound:.2f}"
    if price > upper_bound:
        return f"高于 IQR 上界 {upper_bound:.2f}"
    return None


def _iqr_explanation(
    positive_count: int,
    q1: float | None,
    q3: float | None,
    iqr: float | None,
    lower_bound: float | None,
    upper_bound: float | None,
    outlier_applied: bool,
) -> str:
    if outlier_applied:
        return (
            f"对 {positive_count} 个正价样本按 P25={q1:.2f}、P75={q3:.2f} 计算 IQR={iqr:.2f}，"
            f"剔除低于 {lower_bound:.2f} 或高于 {upper_bound:.2f} 的样本。"
        )
    if positive_count < MIN_MARKET_SAMPLES:
        return "有效正价样本少于 5 个，本轮不执行离群剔除。"
    return "样本离散度不足（IQR=0），本轮不执行离群剔除。"


def _apply_iqr_filter(
    positive: list[dict[str, Any]], excluded: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按 IQR 规则剔除离群样本，返回有效样本与离群统计信息。"""
    prices = sorted(sample["price"] for sample in positive)
    q1 = _percentile(prices, 0.25) if prices else None
    q3 = _percentile(prices, 0.75) if prices else None
    lower_bound: float | None = None
    upper_bound: float | None = None
    outlier_applied = False
    iqr: float | None = None
    valid = positive
    if len(positive) >= MIN_MARKET_SAMPLES and q1 is not None and q3 is not None:
        iqr = q3 - q1
        if iqr > 0:
            lower_bound = q1 - IQR_MULTIPLIER * iqr
            upper_bound = q3 + IQR_MULTIPLIER * iqr
            outlier_applied = True
            valid, excluded = _split_iqr_samples(positive, excluded, lower_bound, upper_bound)
    explanation = _iqr_explanation(
        len(positive), q1, q3, iqr, lower_bound, upper_bound, outlier_applied,
    )
    stats = {
        "q1": q1, "q3": q3, "lower_bound": lower_bound,
        "upper_bound": upper_bound, "applied": outlier_applied,
        "explanation": explanation,
    }
    return valid, stats


def _split_iqr_samples(
    positive: list[dict[str, Any]],
    excluded: list[dict[str, Any]],
    lower_bound: float,
    upper_bound: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    valid: list[dict[str, Any]] = []
    for sample in positive:
        reason = _iqr_outlier_reason(sample, lower_bound, upper_bound)
        if reason is None:
            valid.append(sample)
            continue
        excluded.append({
            "item_id": sample["item_id"], "title": sample["title"],
            "price": sample["price"], "captured_at": _iso(sample["captured_at"]),
            "reason": reason,
        })
    return valid, excluded


def _tier_for(sample_count: int) -> tuple[str, str, str | None]:
    if sample_count >= MIN_MARKET_SAMPLES:
        return "market", "市场基准", None
    if sample_count > 0:
        return "reference", "参考价", (
            f"有效样本不足：当前仅有 {sample_count} 个同款/相近配置在售样本，按参考价展示。"
        )
    return "unavailable", "暂无市场基准", "样本不足：当前没有可匹配的同款/相近配置在售样本。"


def _current_percentile(current_price: float | None, prices: list[float]) -> float | None:
    if current_price is None or current_price <= 0 or not prices:
        return None
    return round(100 * sum(price <= current_price for price in prices) / len(prices), 1)


def _round_or_none(value: float | None) -> float | None:
    if value is None:
        return None
    return round(value, 2)


def _resolve_current_item(
    repo: Repository,
    item: dict[str, Any] | None,
    task: dict[str, Any] | None,
    user_id: str | None,
) -> tuple[str, str | None, str | None, dict[str, Any] | None]:
    if item:
        title = item.get("title", "")
        task_id = item.get("task_id")
    else:
        title = ""
        task_id = task.get("id") if task else None
    if task is None and task_id:
        task = repo.get_task(task_id, user_id=user_id)
    keyword = task.get("keyword") if task else None
    return title, task_id, keyword, task


def _collect_matched_samples(
    repo: Repository,
    item_id: str,
    *,
    days: int,
    user_id: str | None,
    current_title: str,
    current_task_id: str | None,
    task_keyword: str | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    candidates = repo.list_latest_listing_samples(
        days=days, user_id=user_id, exclude_item_id=item_id,
    )
    matched = []
    for sample in candidates:
        match = _match_sample(current_title, current_task_id, task_keyword, sample)
        if match is not None:
            matched.append({**sample, **match})
    return candidates, matched


def _partition_positive_samples(
    matched: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    excluded: list[dict[str, Any]] = []
    positive: list[dict[str, Any]] = []
    for sample in matched:
        if sample["price"] <= 0:
            excluded.append(_exclude_invalid_price(sample))
        else:
            positive.append(sample)
    return positive, excluded


def _compute_market_metrics(
    valid: list[dict[str, Any]], current_price: float | None,
) -> dict[str, Any]:
    valid_prices = sorted(sample["price"] for sample in valid)
    median_price = _percentile(valid_prices, 0.5) if valid_prices else None
    p25 = _percentile(valid_prices, 0.25) if valid_prices else None
    p75 = _percentile(valid_prices, 0.75) if valid_prices else None
    updated_at = max((sample["captured_at"] for sample in valid), default=None)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    current_percentile = _current_percentile(current_price, valid_prices)
    current_vs_median_pct = None
    if current_price is not None and median_price:
        current_vs_median_pct = round((current_price - median_price) / median_price * 100, 1)
    return {
        "valid_prices": valid_prices,
        "sample_count": len(valid_prices),
        "median_price": median_price,
        "p25": p25,
        "p75": p75,
        "updated_at": updated_at,
        "now": now,
        "current_percentile": current_percentile,
        "current_vs_median_pct": current_vs_median_pct,
    }


class MarketBenchmarkService:
    def __init__(self, repo: Repository):
        self.repo = repo

    def build(
        self,
        item_id: str,
        *,
        days: int,
        user_id: str | None = None,
        task: dict[str, Any] | None = None,
        current_price: float | None = None,
    ) -> dict[str, Any]:
        item = self.repo.get_item(item_id, user_id=user_id)
        current_title, current_task_id, task_keyword, task = _resolve_current_item(
            self.repo, item, task, user_id,
        )
        candidates, matched = _collect_matched_samples(
            self.repo,
            item_id,
            days=days,
            user_id=user_id,
            current_title=current_title,
            current_task_id=current_task_id,
            task_keyword=task_keyword,
        )
        positive, excluded = _partition_positive_samples(matched)
        valid, stats = _apply_iqr_filter(positive, excluded)
        metrics = _compute_market_metrics(valid, current_price)
        tier, label, insufficient_reason = _tier_for(metrics["sample_count"])
        match_modes = {sample["mode"] for sample in valid}
        valid_prices = metrics["valid_prices"]
        return {
            "price_type": "listing",
            "price_type_label": "采集价（在售价）",
            "tier": tier,
            "label": label,
            "window_days": days,
            "candidate_count": len(candidates),
            "matched_count": len(matched),
            "sample_count": metrics["sample_count"],
            "excluded_count": len(excluded),
            "median_price": _round_or_none(metrics["median_price"]),
            "p25_price": _round_or_none(metrics["p25"]),
            "p75_price": _round_or_none(metrics["p75"]),
            "min_price": round(valid_prices[0], 2) if valid_prices else None,
            "max_price": round(valid_prices[-1], 2) if valid_prices else None,
            "current_percentile": metrics["current_percentile"],
            "current_vs_median_pct": metrics["current_vs_median_pct"],
            "updated_at": _iso(metrics["updated_at"]),
            "confidence": _confidence(
                metrics["sample_count"], metrics["updated_at"], match_modes, metrics["now"],
            ),
            "match_summary": {
                "task_id": current_task_id,
                "keyword": task_keyword,
                "modes": sorted(match_modes),
                "description": "同任务且标题相似，或标题高度相似并共享型号/配置特征；已排除当前商品。",
            },
            "outlier_rule": {
                "method": "IQR",
                "multiplier": IQR_MULTIPLIER,
                "q1": _round_or_none(stats["q1"]),
                "q3": _round_or_none(stats["q3"]),
                "lower_bound": _round_or_none(stats["lower_bound"]),
                "upper_bound": _round_or_none(stats["upper_bound"]),
                "applied": stats["applied"],
                "explanation": stats["explanation"],
            },
            "excluded_samples": excluded,
            "insufficient_reason": insufficient_reason,
            "note": "基准来自本机采集的同款/相近配置在售价，不代表平台成交价。",
        }