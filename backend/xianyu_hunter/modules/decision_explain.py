"""FR-29 决策解释与反事实推导（T06797）

设计口径（任务验收）：
- 解释可追溯到因子：推荐/不推荐理由逐条挂到评分维度（professional/credit/
  dispute/price），给出该维度得分、权重、加权贡献与评估器产出的因子句子；
  结论直接使用评估时保存的 score/risk_level/dimension_scores/reject_reasons，
  保证与详情页展示一致，不引入第二套口径。
- 反事实不承诺结果：what-if 只接受白名单结构化字段（价格、卖家在售数），
  用当前数据快照重建评分输入、调用 Evaluator 做确定性重算 before→after；
  输出固定免责声明，且重算基线与保存分的偏差会如实标注（数据漂移）。
- 不输出无法验证的市场判断：不接受自由文本问题，不预测价格走势、
  不判断"会不会再降"；非白名单字段直接拒绝并说明可问范围。
"""
from __future__ import annotations

from dataclasses import replace

from xianyu_hunter.domain.evaluation import EvalResult
from xianyu_hunter.domain.item import ItemDetail
from xianyu_hunter.domain.seller import SellerProfile
from xianyu_hunter.modules.evaluator import Evaluator, PriceRange

DIMENSION_LABELS = {
    "professional": "专业度",
    "credit": "信用",
    "dispute": "纠纷",
    "price": "价格",
}

DISCLAIMER = (
    "反事实为基于现有评分因子的确定性重算，仅反映"
    "「如果这两项输入变了，评分会怎么变」；"
    "不构成成交、降价或平台排序结果的承诺。"
)

_WHAT_IF_LABELS = {
    "price": "商品价格",
    "seller_on_sale_count": "卖家在售数",
}


def _reasons_by_dimension(reasons: list[str]) -> dict[str, list[str]]:
    """把评估器 reasons 句子按维度标签前缀归类（无前缀的进通用组）。"""
    grouped: dict[str, list[str]] = {}
    for text in reasons or []:
        matched = "general"
        for key, label in DIMENSION_LABELS.items():
            if str(text).startswith(f"[{label}]"):
                matched = key
                break
        grouped.setdefault(matched, []).append(str(text))
    return grouped


def _build_factors(dimension_scores: dict, weights: dict[str, int], weight_sum: int) -> list[dict]:
    """按维度标签顺序生成因子得分与加权贡献。"""
    factors = []
    for key, label in DIMENSION_LABELS.items():
        raw = dimension_scores.get(key)
        score = int(raw) if isinstance(raw, (int, float)) else None
        weight = int(weights.get(key, 0))
        contribution = None if score is None else round(score * weight / weight_sum, 1)
        factors.append({
            "dimension": key, "label": label, "score": score,
            "weight": weight, "contribution": contribution,
        })
    return factors


def _build_why(passed: bool, positives: list[dict], negatives: list[dict], general: list[str]) -> list[str]:
    """根据结论组装可追溯的自然语言解释。"""
    why: list[str] = []
    if passed:
        for f in positives:
            why.append(
                f"{f['label']}维度得分 {f['score']}，加权贡献 {f['contribution']} 分，"
                f"是主要支撑项"
            )
    else:
        for f in negatives:
            why.append(
                f"{f['label']}维度得分仅 {f['score']}（权重 {f['weight']}），"
                f"是主要拖累项"
            )
    why.extend(general)
    return why


def _saving_note(price: float | None, target_max_price: float | None) -> str | None:
    if price is None or not target_max_price:
        return None
    gap = round(target_max_price - price, 2)
    if gap > 0:
        gap_text = f"低 {format(gap, '.2f')} 元"
    elif gap < 0:
        gap_text = f"高出 {format(-gap, '.2f')} 元"
    else:
        gap_text = "持平"
    return f"当前价 {price} 相对任务最高可接受价 {target_max_price} {gap_text}"


def explain_decision(
    *,
    saved_score: int,
    saved_risk_level: str,
    dimension_scores: dict,
    reject_reasons: list[str],
    weights: dict[str, int],
    data_quality: str | None = None,
    price: float | None = None,
    target_max_price: float | None = None,
) -> dict:
    """解释"为什么推荐 / 为什么不推荐"，每个结论可追溯到因子。"""
    weight_sum = sum(weights.values()) or 100
    factors = _build_factors(dimension_scores, weights, weight_sum)

    scored = [f for f in factors if f["contribution"] is not None]
    positives = sorted(scored, key=lambda f: -f["contribution"])[:2]
    negatives = sorted(
        [f for f in scored if f["score"] is not None and f["score"] < 70],
        key=lambda f: f["score"],
    )[:2]

    # 因子句子归类：挂到对应维度，供前端"追溯到因子"展开
    reason_groups = _reasons_by_dimension(list(reject_reasons or []))
    for f in factors:
        f["reasons"] = reason_groups.get(f["dimension"], [])
    general_reasons = reason_groups.get("general", [])

    passed = saved_score >= 60 and saved_risk_level in ("low", "medium")
    verdict = "recommended" if passed else "not_recommended"
    headline = (
        f"综合评分 {saved_score}（{saved_risk_level}），达到推荐线" if passed
        else f"综合评分 {saved_score}（{saved_risk_level}），未达推荐线"
    )
    why = _build_why(passed, positives, negatives, general_reasons)
    saving_note = _saving_note(price, target_max_price)
    return {
        "verdict": verdict,
        "headline": headline,
        "score": saved_score,
        "risk_level": saved_risk_level,
        "data_quality": data_quality,
        "factors": factors,
        "why": why,
        "reject_reasons": list(reject_reasons or []),
        "price_context": saving_note,
        "traceable": True,
    }


def _reject(error: str) -> dict:
    return {"accepted": False, "error": error, "supported_fields": sorted(_WHAT_IF_LABELS)}


def _apply_what_if(
    item: ItemDetail, seller: SellerProfile | None, what_if: dict,
) -> tuple[ItemDetail, SellerProfile | None, list[dict], str | None]:
    """应用白名单字段替换，返回 (new_item, new_seller, applied, error)。"""
    new_item = item
    new_seller = seller
    applied: list[dict] = []
    if "price" in what_if:
        value = what_if["price"]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
            return new_item, new_seller, applied, "price 必须为正数"
        new_item = replace(item, price=round(float(value), 2))
        applied.append({"field": "price", "label": _WHAT_IF_LABELS["price"],
                        "from": item.price, "to": new_item.price})
    if "seller_on_sale_count" in what_if:
        value = what_if["seller_on_sale_count"]
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return new_item, new_seller, applied, "seller_on_sale_count 必须为非负整数"
        if new_seller is None:
            return new_item, new_seller, applied, "该商品缺少卖家画像，无法重算卖家在售数假设"
        new_seller = replace(new_seller, on_sale_count=value)
        applied.append({"field": "seller_on_sale_count",
                        "label": _WHAT_IF_LABELS["seller_on_sale_count"],
                        "from": seller.on_sale_count, "to": value})
    return new_item, new_seller, applied, None


def _eval_snapshot(r: EvalResult) -> dict:
    return {
        "score": r.score,
        "risk_level": r.risk_level.value if hasattr(r.risk_level, "value") else str(r.risk_level),
        "is_passed": bool(r.is_passed),
        "should_auto_buy": bool(r.should_auto_buy()),
    }


def _changed_dimensions(before: EvalResult, after: EvalResult) -> dict:
    changed: dict = {}
    for key in DIMENSION_LABELS:
        b = before.dimension_scores.get(key)
        a = after.dimension_scores.get(key)
        if b != a:
            changed[key] = {"label": DIMENSION_LABELS[key], "before": b, "after": a}
    return changed


def counterfactual(
    evaluator: Evaluator,
    item: ItemDetail,
    seller: SellerProfile | None,
    what_if: dict,
    *,
    price_range: PriceRange | None = None,
    saved_score: int | None = None,
) -> dict:
    """反事实推导：白名单字段替换后确定性重算，before→after，不承诺结果。

    what_if 支持：{"price": float}、{"seller_on_sale_count": int}。
    非白名单/非法值 → rejected（不猜测、不外推市场判断）。
    """
    if not what_if:
        return _reject("缺少 what-if 条件")
    for key in what_if:
        if key not in _WHAT_IF_LABELS:
            return _reject(f"不支持的反事实字段：{key}；无法验证的假设不参与重算")

    new_item, new_seller, applied, error = _apply_what_if(item, seller, what_if)
    if error:
        return _reject(error)

    baseline_seller = seller or SellerProfile(id="")
    before: EvalResult = evaluator.evaluate(item, baseline_seller, price_range)
    after: EvalResult = evaluator.evaluate(new_item, new_seller or baseline_seller, price_range)

    drift = None
    if saved_score is not None and saved_score != before.score:
        drift = (
            f"注意：以当前数据重算的基线分为 {before.score}，"
            f"与评估时保存的 {saved_score} 不一致（画像或价格已更新）；"
            "before/after 均以本次重算为准。"
        )
    before_snapshot = _eval_snapshot(before)
    after_snapshot = _eval_snapshot(after)
    return {
        "accepted": True,
        "applied": applied,
        "before": before_snapshot,
        "after": after_snapshot,
        "score_delta": after.score - before.score,
        "verdict_change": before_snapshot["is_passed"] != after_snapshot["is_passed"],
        "changed_dimensions": _changed_dimensions(before, after),
        "data_drift_note": drift,
        "disclaimer": DISCLAIMER,
    }
