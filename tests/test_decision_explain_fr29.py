"""FR-29 决策解释与反事实推导（T06797）测试

分层：
- 单元：explain_decision 因子追溯 / counterfactual 白名单与重算契约
- REST：bare FastAPI + 单 router + 手挂 container（隔离主 app 生命周期，
  避免触发内网穿透隧道等外部副作用）
"""
from __future__ import annotations

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from xianyu_hunter.domain.item import ItemDetail
from xianyu_hunter.domain.seller import SellerProfile
from xianyu_hunter.infra.db_models import EvaluationRow, ItemRow, SellerRow
from xianyu_hunter.modules.decision_explain import (
    DISCLAIMER,
    counterfactual,
    explain_decision,
)
from xianyu_hunter.modules.evaluator import (
    EvaluationThresholds,
    Evaluator,
    PriceRange,
)

WEIGHTS = {"professional": 30, "credit": 30, "dispute": 25, "price": 15}


def _make_evaluator() -> Evaluator:
    return Evaluator(
        thresholds=EvaluationThresholds(),
        weights=dict(WEIGHTS),
        professional_keywords=["批发", "清仓"],
    )


def _good_seller(**over) -> SellerProfile:
    base = dict(id="s1", nick="个人闲置", credit_score=720, register_days=900,
                on_sale_count=3, sold_count=25, top_category_ratio=0.2,
                post_count_30d=2, bad_review_count=0, in_blacklist=False)
    base.update(over)
    return SellerProfile(**base)


def _item(price: float = 500.0) -> ItemDetail:
    return ItemDetail(id="i1", title="二手相机", price=price, want_cnt=30,
                      view_cnt=500, seller_id="s1")


# ============== explain_decision：可追溯到因子 ==============

def test_explain_recommended_factors_traceable():
    out = explain_decision(
        saved_score=85, saved_risk_level="low",
        dimension_scores={"professional": 90, "credit": 85, "dispute": 80, "price": 70},
        reject_reasons=[], weights=WEIGHTS,
    )
    assert out["verdict"] == "recommended"
    assert out["traceable"] is True
    assert len(out["factors"]) == 4
    price_f = next(f for f in out["factors"] if f["dimension"] == "price")
    assert price_f["weight"] == 15
    assert price_f["contribution"] == pytest.approx(70 * 15 / 100)
    assert out["why"]  # 支撑项说明存在


def test_explain_not_recommended_groups_dimension_reasons():
    out = explain_decision(
        saved_score=42, saved_risk_level="high",
        dimension_scores={"professional": 30, "credit": 55, "dispute": 60, "price": 40},
        reject_reasons=["[价格] 远低于市场价，疑似引流", "[信用] 信用分偏低"],
        weights=WEIGHTS,
    )
    assert out["verdict"] == "not_recommended"
    price_f = next(f for f in out["factors"] if f["dimension"] == "price")
    assert "[价格] 远低于市场价，疑似引流" in price_f["reasons"]
    credit_f = next(f for f in out["factors"] if f["dimension"] == "credit")
    assert credit_f["reasons"]
    assert any("价格维度得分仅" in w for w in out["why"])


def test_explain_reject_reasons_kept_verbatim():
    reasons = ["一票否决：命中黑名单"]
    out = explain_decision(saved_score=0, saved_risk_level="extreme",
                           dimension_scores={}, reject_reasons=reasons, weights=WEIGHTS)
    assert out["reject_reasons"] == reasons
    assert any("黑名单" in w for w in out["why"])


# ============== counterfactual：白名单 + 不承诺结果 ==============

def test_counterfactual_rejects_unknown_field():
    ev = _make_evaluator()
    out = counterfactual(ev, _item(), _good_seller(), {"market_outlook": "会涨"})
    assert out["accepted"] is False
    assert "不支持" in out["error"]
    assert set(out["supported_fields"]) == {"price", "seller_on_sale_count"}


def test_counterfactual_rejects_empty_and_invalid_values():
    ev = _make_evaluator()
    assert counterfactual(ev, _item(), _good_seller(), {})["accepted"] is False
    assert counterfactual(ev, _item(), _good_seller(), {"price": 0})["accepted"] is False
    assert counterfactual(ev, _item(), _good_seller(), {"price": True})["accepted"] is False
    assert counterfactual(ev, _item(), _good_seller(),
                          {"seller_on_sale_count": -1})["accepted"] is False


def test_counterfactual_rejects_missing_seller_profile():
    ev = _make_evaluator()
    out = counterfactual(ev, _item(), None, {"seller_on_sale_count": 5})
    assert out["accepted"] is False
    assert "卖家画像" in out["error"]


def test_counterfactual_recompute_contract():
    ev = _make_evaluator()
    pr = PriceRange(max_price=1000.0)
    out = counterfactual(ev, _item(500.0), _good_seller(), {"price": 300.0},
                         price_range=pr, saved_score=None)
    assert out["accepted"] is True
    assert out["applied"][0] == {"field": "price", "label": "商品价格",
                                 "from": 500.0, "to": 300.0}
    for snap in (out["before"], out["after"]):
        assert isinstance(snap["score"], int)
        assert snap["risk_level"] in ("low", "medium", "high", "extreme", "unknown")
    assert out["score_delta"] == out["after"]["score"] - out["before"]["score"]
    assert out["disclaimer"] == DISCLAIMER
    # 假设只动了价格 → 未受影响维度必须逐字不变（确定性）
    assert set(out["changed_dimensions"]) <= {"price"}


def test_counterfactual_on_sale_change_only_touches_seller_dims():
    ev = _make_evaluator()
    out = counterfactual(ev, _item(), _good_seller(on_sale_count=80),
                         {"seller_on_sale_count": 2})
    assert out["accepted"] is True
    assert set(out["changed_dimensions"]) <= {"professional"}


def test_counterfactual_flags_data_drift_honestly():
    ev = _make_evaluator()
    out = counterfactual(ev, _item(), _good_seller(), {"price": 480.0},
                         saved_score=12)
    assert out["accepted"] is True
    assert out["data_drift_note"] and "12" in out["data_drift_note"]


def test_counterfactual_deterministic_repeat():
    ev = _make_evaluator()
    a = counterfactual(ev, _item(500.0), _good_seller(), {"price": 300.0})
    b = counterfactual(ev, _item(500.0), _good_seller(), {"price": 300.0})
    assert a["before"] == b["before"] and a["after"] == b["after"]


# ============== REST：隔离 app（bare FastAPI + 手挂 container） ==============

class _FakeContainer:
    def __init__(self, repo):
        self.repo = repo


@pytest.fixture()
def client(tmp_path):
    from xianyu_hunter.infra.repository import Repository
    from xianyu_hunter.web.routes import api_opportunities

    repo = Repository(db_path=str(tmp_path / "fr29.db"))
    with repo.engine.begin() as conn:
        conn.execute(ItemRow.__table__.insert().values(
            id="i1", user_id="default", task_id=None, seller_id="s1",
            title="二手相机", price=500.0, want_cnt=30, view_cnt=500,
            description="自用一年", is_sold=0,
        ))
        conn.execute(SellerRow.__table__.insert().values(
            id="s1", nick="个人闲置", credit_score=720, register_days=900,
            on_sale_count=3, sold_count=25, top_category_ratio=0.2,
            post_count_30d=2, bad_review_count=0, in_blacklist=0,
        ))
        conn.execute(EvaluationRow.__table__.insert().values(
            item_id="i1", seller_id="s1", user_id="default", score=85,
            risk_level="low",
            dimension_scores=json.dumps(
                {"professional": 90, "credit": 85, "dispute": 80, "price": 70}),
            reject_reasons=json.dumps([]),
        ))
    app = FastAPI()
    app.include_router(api_opportunities.router)
    app.state.container = _FakeContainer(repo)

    def _override():
        return _FakeContainer(repo)

    from xianyu_hunter.web.deps import get_container
    app.dependency_overrides[get_container] = _override
    with TestClient(app) as c:
        yield c


def test_rest_explain_404_without_evaluation(client):
    assert client.get("/api/opportunities/nope/explain").status_code == 404


def test_rest_explain_returns_factors_and_guide(client):
    resp = client.get("/api/opportunities/i1/explain")
    assert resp.status_code == 200
    body = resp.json()
    assert body["explanation"]["verdict"] == "recommended"
    assert len(body["explanation"]["factors"]) == 4
    guide = body["counterfactual_guide"]
    assert "price" in guide["supported_fields"]
    assert guide["disclaimer"] == DISCLAIMER


def test_rest_counterfactual_requires_field(client):
    resp = client.post("/api/opportunities/i1/counterfactual", json={})
    assert resp.status_code == 400


def test_rest_counterfactual_price_what_if(client):
    resp = client.post("/api/opportunities/i1/counterfactual",
                       json={"price": 300})
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is True
    assert body["applied"][0]["to"] == 300.0
    assert body["disclaimer"] == DISCLAIMER
    assert "before" in body and "after" in body


def test_rest_counterfactual_rejects_unsupported_via_validation(client):
    # 非白名单字段被 pydantic 忽略后等价于"无字段"→ 400，不猜测
    resp = client.post("/api/opportunities/i1/counterfactual",
                       json={"market_trend": "up"})
    assert resp.status_code == 400
