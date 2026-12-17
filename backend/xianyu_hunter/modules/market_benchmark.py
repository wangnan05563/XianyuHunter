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


class MarketBenchmarkService:
    def __init__(self, repo: Repository):
        self.repo = repo

    def build(  # NOSONAR - 基准构建流水线按样本过滤/离群值/分位数顺序展开，便于审计口径
        self,
        item_id: str,
        *,
        days: int,
        user_id: str | None = None,
        task: dict[str, Any] | None = None,
        current_price: float | None = None,
    ) -> dict[str, Any]:
        item = self.repo.get_item(item_id, user_id=user_id)
        if item:
            current_title = item.get("title", "")
            current_task_id = item.get("task_id")
        else:
            current_title = ""
            current_task_id = task.get("id") if task else None
        if task is None and current_task_id:
            task = self.repo.get_task(current_task_id, user_id=user_id)
        task_keyword = task.get("keyword") if task else None

        candidates = self.repo.list_latest_listing_samples(
            days=days,
            user_id=user_id,
            exclude_item_id=item_id,
        )
        matched: list[dict[str, Any]] = []
        for sample in candidates:
            match = _match_sample(current_title, current_task_id, task_keyword, sample)
            if match is not None:
                matched.append({**sample, **match})

        excluded: list[dict[str, Any]] = []
        positive: list[dict[str, Any]] = []
        for sample in matched:
            if sample["price"] <= 0:
                excluded.append({
                    "item_id": sample["item_id"],
                    "title": sample["title"],
                    "price": sample["price"],
                    "captured_at": _iso(sample["captured_at"]),
                    "reason": "无效在售价：价格必须大于 0",
                })
            else:
                positive.append(sample)

        sorted_prices = sorted(sample["price"] for sample in positive)
        q1 = _percentile(sorted_prices, 0.25) if sorted_prices else None
        q3 = _percentile(sorted_prices, 0.75) if sorted_prices else None
        lower_bound = None
        upper_bound = None
        outlier_applied = False
        valid = positive
        if len(positive) >= MIN_MARKET_SAMPLES and q1 is not None and q3 is not None:
            iqr = q3 - q1
            if iqr > 0:
                lower_bound = q1 - IQR_MULTIPLIER * iqr
                upper_bound = q3 + IQR_MULTIPLIER * iqr
                outlier_applied = True
                valid = []
                for sample in positive:
                    if sample["price"] < lower_bound or sample["price"] > upper_bound:
                        excluded.append({
                            "item_id": sample["item_id"],
                            "title": sample["title"],
                            "price": sample["price"],
                            "captured_at": _iso(sample["captured_at"]),
                            "reason": (
                                f"低于 IQR 下界 {lower_bound:.2f}"
                                if sample["price"] < lower_bound
                                else f"高于 IQR 上界 {upper_bound:.2f}"
                            ),
                        })
                    else:
                        valid.append(sample)
            outlier_explanation = (
                f"对 {len(positive)} 个正价样本按 P25={q1:.2f}、P75={q3:.2f} 计算 IQR={iqr:.2f}，"
                f"剔除低于 {lower_bound:.2f} 或高于 {upper_bound:.2f} 的样本。"
                if outlier_applied
                else "样本离散度不足（IQR=0），本轮不执行离群剔除。"
            )
        elif len(positive) < MIN_MARKET_SAMPLES:
            outlier_explanation = "有效正价样本少于 5 个，本轮不执行离群剔除。"
        else:
            outlier_explanation = "暂无可计算样本。"

        valid_prices = sorted(sample["price"] for sample in valid)
        sample_count = len(valid_prices)
        median_price = _percentile(valid_prices, 0.5) if valid_prices else None
        p25 = _percentile(valid_prices, 0.25) if valid_prices else None
        p75 = _percentile(valid_prices, 0.75) if valid_prices else None
        updated_at = max((sample["captured_at"] for sample in valid), default=None)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        current_percentile = None
        current_vs_median_pct = None
        if current_price is not None and current_price > 0 and valid_prices:
            current_percentile = round(
                100 * sum(price <= current_price for price in valid_prices) / sample_count,
                1,
            )
        if current_price is not None and median_price:
            current_vs_median_pct = round((current_price - median_price) / median_price * 100, 1)

        if sample_count >= MIN_MARKET_SAMPLES:
            tier = "market"
            label = "市场基准"
            insufficient_reason = None
        elif sample_count > 0:
            tier = "reference"
            label = "参考价"
            insufficient_reason = f"有效样本不足：当前仅有 {sample_count} 个同款/相近配置在售样本，按参考价展示。"
        else:
            tier = "unavailable"
            label = "暂无市场基准"
            insufficient_reason = "样本不足：当前没有可匹配的同款/相近配置在售样本。"

        match_modes = {sample["mode"] for sample in valid}
        return {
            "price_type": "listing",
            "price_type_label": "采集价（在售价）",
            "tier": tier,
            "label": label,
            "window_days": days,
            "candidate_count": len(candidates),
            "matched_count": len(matched),
            "sample_count": sample_count,
            "excluded_count": len(excluded),
            "median_price": round(median_price, 2) if median_price is not None else None,
            "p25_price": round(p25, 2) if p25 is not None else None,
            "p75_price": round(p75, 2) if p75 is not None else None,
            "min_price": round(valid_prices[0], 2) if valid_prices else None,
            "max_price": round(valid_prices[-1], 2) if valid_prices else None,
            "current_percentile": current_percentile,
            "current_vs_median_pct": current_vs_median_pct,
            "updated_at": _iso(updated_at),
            "confidence": _confidence(sample_count, updated_at, match_modes, now),
            "match_summary": {
                "task_id": current_task_id,
                "keyword": task_keyword,
                "modes": sorted(match_modes),
                "description": "同任务且标题相似，或标题高度相似并共享型号/配置特征；已排除当前商品。",
            },
            "outlier_rule": {
                "method": "IQR",
                "multiplier": IQR_MULTIPLIER,
                "q1": round(q1, 2) if q1 is not None else None,
                "q3": round(q3, 2) if q3 is not None else None,
                "lower_bound": round(lower_bound, 2) if lower_bound is not None else None,
                "upper_bound": round(upper_bound, 2) if upper_bound is not None else None,
                "applied": outlier_applied,
                "explanation": outlier_explanation,
            },
            "excluded_samples": excluded,
            "insufficient_reason": insufficient_reason,
            "note": "基准来自本机采集的同款/相近配置在售价，不代表平台成交价。",
        }
