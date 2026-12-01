# tests/test_visual_similarity_fr34.py
"""T06802 FR-34 本地视觉相似辅助筛选测试（注入假 encoder，不依赖真实 ONNX 模型与网络）"""
import base64
import time

import pytest

from xianyu_hunter.modules.evaluator import EvalResult, RiskLevel
from xianyu_hunter.modules.visual_similarity import (
    MAX_REF_IMAGES,
    VISUAL_NOTE,
    VisualSimilarityService,
    cosine,
    maybe_eval_visual,
)


def du(raw: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def fake_encoder(data: bytes) -> list[float]:
    # 首字节决定向量方向：相同图片 → cos=1；反向 → cos<0
    v = float(data[0])
    return [v, 1.0, 0.5]


def svc(**kw) -> VisualSimilarityService:
    return VisualSimilarityService(encoder=fake_encoder, **kw)


class _Task:
    def __init__(self, cfg):
        self.eval_config = cfg


class _Item:
    def __init__(self, urls):
        self.image_urls = urls
        self.thumb_url = urls[0] if urls else None


def _result(score=60):
    return EvalResult(
        score=score,
        risk_level=RiskLevel.MEDIUM,
        dimension_scores={"price": 50},
        reject_reasons=[],
        data_quality="full",
    )


def test_cosine_basics():
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert cosine([], [1]) == 0.0


def test_note_constant():
    assert VISUAL_NOTE == "视觉辅助，非真伪鉴定"


def test_hit_degrades_nothing_and_boosts():
    out = svc().score_item([du(b"\x05x")], {"ref_images": [du(b"\x05y")], "threshold": 0.7})
    assert out["degraded"] is False and out["hit"] is True
    ev = _result(60)
    new = _Evaluator().apply(ev, out)
    assert new.score == 65
    assert new.dimension_scores["visual_note"] == VISUAL_NOTE
    # 原对象不可变
    assert ev.score == 60 and "visual_similarity" not in ev.dimension_scores


def test_low_similarity_penalty():
    # [0,1,0.5] vs [10,1,0.5] 的 cos < 0.3 不成立，用反向构造低分
    def enc(data):
        return [1.0, 0.0] if data[0] == 1 else [-0.99, 0.01]
    s = VisualSimilarityService(encoder=enc)
    out = s.score_item([du(b"\x01")], {"ref_images": [du(b"\x02")], "low_threshold": 0.3})
    assert out["hit"] is False and out["low"] is True
    new = _Evaluator().apply(_result(60), out)
    assert new.score == 57


def test_degraded_keeps_score():
    out = svc().score_item([du(b"ab")], {"ref_images": []})
    assert out["degraded"] and out["reason"] == "no_ref_images"
    new = _Evaluator().apply(_result(60), out)
    assert new.score == 60
    assert new.dimension_scores["visual_degraded"] == "no_ref_images"
    assert new.dimension_scores["visual_note"] == VISUAL_NOTE


def test_ref_images_capped_at_ten():
    calls = []

    def counting(data):
        calls.append(len(data))
        return fake_encoder(data)

    s = VisualSimilarityService(encoder=counting)
    refs = [du(bytes([i])) for i in range(15)]
    s.score_item([du(b"\x01")], {"ref_images": refs})
    assert len(calls) == MAX_REF_IMAGES + 1  # 10 参考图 + 1 候选图


def test_no_item_image_degrades():
    out = svc().score_item([], {"ref_images": [du(b"\x01")]})
    assert out["degraded"] and out["reason"] == "no_item_image"


def test_encoder_exception_degrades():
    def boom(data):
        raise ValueError("bad image")
    s = VisualSimilarityService(encoder=boom)
    out = s.score_item([du(b"\x01")], {"ref_images": [du(b"\x02")]})
    assert out["degraded"] and out["reason"].startswith("image_error")


def test_infer_timeout_degrades():
    def slow(data):
        time.sleep(2)
        return [1.0]
    s = VisualSimilarityService(encoder=slow)
    t0 = time.monotonic()
    out = s.score_item([du(b"\x01")], {"ref_images": [du(b"\x02")], "timeout": 0.2})
    assert out["degraded"] and out["reason"] == "infer_timeout"
    assert time.monotonic() - t0 < 1.5  # 超时上限生效，未等推理完成


def test_model_unavailable_service(monkeypatch):
    monkeypatch.delenv("XH_VISUAL_MODEL_PATH", raising=False)
    s = VisualSimilarityService()  # 默认 encoder 工厂：仓库无 visual onnx → 不可用
    assert s.available() is False
    out = s.score_item([du(b"\x01")], {"ref_images": [du(b"\x02")]})
    assert out["degraded"] and out["reason"] == "model_unavailable"


def test_maybe_eval_visual_disabled_paths():
    assert maybe_eval_visual(_Task(None), _Item(["a"])) is None
    assert maybe_eval_visual(_Task({}), _Item(["a"])) is None
    assert maybe_eval_visual(_Task({"visual": {"enabled": False, "ref_images": ["x"]}}), _Item(["a"])) is None
    assert maybe_eval_visual({"other": 1}, _Item(["a"])) is None


def test_maybe_eval_visual_enabled_and_dict_task():
    task = {"eval_config": {"visual": {"enabled": True, "ref_images": [du(b"\x05z")]}}}
    out = maybe_eval_visual(task, _Item([du(b"\x05w")]), service=svc())
    assert out is not None and out["hit"] is True


def test_maybe_eval_visual_swallows_service_crash():
    class Exploding:
        def score_item(self, *a, **k):
            raise RuntimeError("internal")
    task = _Task({"visual": {"enabled": True, "ref_images": ["x"]}})
    assert maybe_eval_visual(task, _Item(["y"]), service=Exploding()) is None


class _Evaluator:
    """直接复用 Evaluator.apply_visual_eval，避免实例化全量配置依赖"""
    from xianyu_hunter.modules.evaluator import Evaluator as _E

    def apply(self, result, visual):
        e = self._E.__new__(self._E)
        e.thresholds = _Th()
        return self._E.apply_visual_eval(e, result, visual)


class _Th:
    auto_buy_score = 80
    pass_score = 60
