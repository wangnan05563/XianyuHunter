"""FR-34 本地视觉相似辅助筛选（T06802）

设计口径：
- 可选信号：task.eval_config.visual = {"enabled": bool, "ref_images": [url|data-url],
  "threshold": float=0.75, "low_threshold": float=0.3, "timeout": float=5.0}
- 参考图最多 10 张（超出截断）；本地 ONNX 图像编码器推理，超时/缺模型/下载失败
  一律降级为「无视觉信号」，绝不影响关键词/价格主链路。
- 结果固定标注 VISUAL_NOTE，提示视觉辅助不构成真伪鉴定。
- 无模型 artifact 时服务不可用（available=False），主链路输出与未启用完全一致。
"""
from __future__ import annotations

import base64
import math
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Callable

MAX_REF_IMAGES = 10
VISUAL_NOTE = "视觉辅助，非真伪鉴定"
DEFAULT_THRESHOLD = 0.75
DEFAULT_LOW_THRESHOLD = 0.3
DEFAULT_TIMEOUT_S = 5.0
DEFAULT_INFER_BUDGET_S = 8.0
_MAX_IMAGE_BYTES = 8 * 1024 * 1024

_VISUAL_DIR = Path(__file__).resolve().parents[1] / "resources" / "visual"

Encoder = Callable[[bytes], list[float]]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def resolve_model_path() -> str | None:
    """ONNX 图像编码器 artifact 定位：env 优先，其次 resources/visual/*.onnx"""
    env = os.environ.get("XH_VISUAL_MODEL_PATH", "").strip()
    if env and Path(env).is_file():
        return env
    if _VISUAL_DIR.is_dir():
        for name in ("clip_image_encoder.int8.onnx", "clip_image_encoder.onnx"):
            p = _VISUAL_DIR / name
            if p.is_file():
                return str(p)
        onnx_files = sorted(_VISUAL_DIR.glob("*.onnx"))
        if onnx_files:
            return str(onnx_files[0])
    return None


def _default_encoder_factory() -> Encoder:
    """惰性构建 onnxruntime 编码器；模型缺失/依赖缺失时抛 RuntimeError"""
    model_path = resolve_model_path()
    if not model_path:
        raise RuntimeError("visual onnx model not found")
    import numpy as np
    import onnxruntime as ort
    from io import BytesIO

    from PIL import Image

    session = ort.InferenceSession(model_path, providers=["CPUExecutionProvider"])
    input_name = session.get_inputs()[0].name

    def encode(image_bytes: bytes) -> list[float]:
        img = Image.open(BytesIO(image_bytes)).convert("RGB").resize((224, 224))
        arr = np.asarray(img, dtype="float32") / 255.0
        arr = (arr - 0.5) / 0.5
        tensor = arr.transpose(2, 0, 1)[None]
        out = session.run(None, {input_name: tensor})[0][0]
        return [float(x) for x in out]

    return encode


def load_image_bytes(url_or_ref: str, timeout_s: float = 5.0) -> bytes:
    """加载参考图/候选图字节：支持 http(s)、data:base64、本地文件路径"""
    ref = (url_or_ref or "").strip()
    if not ref:
        raise ValueError("empty image ref")
    if ref.startswith("data:"):
        _, _, b64 = ref.partition(",")
        data = base64.b64decode(b64)
    elif ref.startswith(("http://", "https://")):
        import httpx

        with httpx.Client(timeout=timeout_s, follow_redirects=True) as client:
            resp = client.get(ref)
            resp.raise_for_status()
            data = resp.content
    else:
        p = Path(ref)
        if not p.is_file():
            raise FileNotFoundError(ref)
        data = p.read_bytes()
    if len(data) > _MAX_IMAGE_BYTES:
        raise ValueError("image too large")
    return data


class VisualSimilarityService:
    """可注入 encoder 便于测试；默认 encoder 依赖本地 ONNX 模型"""

    def __init__(self, encoder: Encoder | None = None, infer_budget_s: float = DEFAULT_INFER_BUDGET_S):
        self._encoder_override = encoder
        self._infer_budget_s = infer_budget_s
        self._encoder: Encoder | None = encoder
        self._unavailable_reason: str | None = None if encoder else None
        self._lock = threading.Lock()
        self._loaded = encoder is not None

    def _ensure_encoder(self) -> Encoder:
        if not self._loaded:
            with self._lock:
                if not self._loaded:
                    try:
                        self._encoder = _default_encoder_factory()
                        self._unavailable_reason = None
                    except Exception as e:  # noqa: BLE001 - 降级主链路
                        self._encoder = None
                        self._unavailable_reason = f"model_unavailable: {e}"
                    self._loaded = True
        if self._encoder is None:
            raise RuntimeError(self._unavailable_reason or "encoder unavailable")
        return self._encoder

    def available(self) -> bool:
        try:
            self._ensure_encoder()
            return True
        except RuntimeError:
            return False

    def _encode_with_timeout(self, data: bytes, timeout_s: float) -> list[float]:
        encoder = self._ensure_encoder()
        # 专用单线程池：ONNX 推理挂死时不阻塞主链路，超时即降级
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="xh-visual")
        try:
            future = pool.submit(encoder, data)
            return future.result(timeout=min(timeout_s, self._infer_budget_s))
        except FutureTimeout:
            future.cancel()
            raise TimeoutError("visual inference timeout") from None
        finally:
            pool.shutdown(wait=False)

    def score_item(
        self,
        item_images: list[str] | None,
        visual_cfg: dict[str, Any],
    ) -> dict[str, Any]:
        """返回 {"enabled","degraded","score","hit","reason","note"}，永不抛异常"""
        refs = [r for r in (visual_cfg.get("ref_images") or []) if str(r).strip()][:MAX_REF_IMAGES]
        threshold = float(visual_cfg.get("threshold", DEFAULT_THRESHOLD))
        timeout_s = float(visual_cfg.get("timeout", DEFAULT_TIMEOUT_S))
        if not refs:
            return _degraded("no_ref_images")
        candidates = [u for u in (item_images or []) if str(u).strip()]
        if not candidates:
            return _degraded("no_item_image")
        try:
            ref_vecs = [self._encode_with_timeout(load_image_bytes(r, timeout_s), timeout_s) for r in refs]
            item_vec = self._encode_with_timeout(load_image_bytes(candidates[0], timeout_s), timeout_s)
            best = max(cosine(rv, item_vec) for rv in ref_vecs)
            best = max(0.0, min(1.0, best))
            return {
                "enabled": True,
                "degraded": False,
                "score": round(best, 4),
                "hit": best >= threshold,
                "low": best < float(visual_cfg.get("low_threshold", DEFAULT_LOW_THRESHOLD)),
                "reason": None,
                "note": VISUAL_NOTE,
            }
        except TimeoutError:
            return _degraded("infer_timeout")
        except RuntimeError:
            return _degraded("model_unavailable")
        except Exception as e:  # noqa: BLE001 - 任何图像/网络异常均降级
            return _degraded(f"image_error: {type(e).__name__}")


def _degraded(reason: str) -> dict[str, Any]:
    return {
        "enabled": True,
        "degraded": True,
        "score": None,
        "hit": False,
        "low": False,
        "reason": reason,
        "note": VISUAL_NOTE,
    }


_service: VisualSimilarityService | None = None
_service_lock = threading.Lock()


def get_visual_service() -> VisualSimilarityService:
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = VisualSimilarityService()
    return _service


def set_visual_service(service: VisualSimilarityService | None) -> None:
    """测试/自定义注入点"""
    global _service
    _service = service


def maybe_eval_visual(task: Any, item: Any, service: VisualSimilarityService | None = None) -> dict[str, Any] | None:
    """worker 接入点：task.eval_config 未启用视觉时返回 None（主链路零变化）

    任何未预期异常也返回 None，绝不阻断评估流程。
    """
    try:
        cfg = getattr(task, "eval_config", None)
        if not isinstance(cfg, dict):
            row_cfg = task.get("eval_config") if isinstance(task, dict) else None
            cfg = row_cfg if isinstance(row_cfg, dict) else None
        if not isinstance(cfg, dict):
            return None
        visual_cfg = cfg.get("visual")
        if not isinstance(visual_cfg, dict) or not visual_cfg.get("enabled"):
            return None
        svc = service or get_visual_service()
        images = getattr(item, "image_urls", None) or ([getattr(item, "thumb_url", None)] if getattr(item, "thumb_url", None) else [])
        return svc.score_item(list(images or []), visual_cfg)
    except Exception:  # noqa: BLE001 - 辅助信号永不冒泡
        return None
