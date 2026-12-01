"""FR-33 设备配对 REST 入口（T06801）

- POST   /api/v3/pairing/code            桌面端生成一次性短时配对码（需已登录）
- POST   /api/v3/pairing/consume         移动端兑换配对码（公开路径，仅私网 Host 放行）
- GET    /api/v3/pairing/devices         已配对设备列表（需已登录）
- DELETE /api/v3/pairing/devices/{id}    撤销设备，令牌立即失效（需已登录）
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from xianyu_hunter.web.services.pairing import (
    CODE_TTL_SECONDS,
    PairingError,
    get_pairing_service,
    lan_ip_candidates,
)

router = APIRouter(prefix="/api/v3/pairing", tags=["pairing"])


def _user_id(request: Request) -> str:
    return getattr(request.state, "user_id", None) or "default"


def _server_port() -> int:
    try:
        from xianyu_hunter.infra.yaml_config import get_config
        return int(get_config().server.port)
    except Exception:
        return 8001


@router.post("/code")
def create_pairing_code(request: Request) -> dict[str, Any]:
    """生成配对码 + 移动端配对 URL（仅局域网 IP，FR-33 默认口径）"""
    try:
        result = get_pairing_service().create_code(_user_id(request))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"配对码生成失败：{e}")
    port = _server_port()
    urls = [
        f"http://{ip}:{port}/xianyu/m/pair?code={result['code']}"
        for ip in lan_ip_candidates()
    ]
    return {
        "ok": bool(urls),
        **result,
        "expires_in": CODE_TTL_SECONDS,
        "pairing_urls": urls,
        # 二维码内容：有局域网 URL 用 URL（扫码直达），否则回退纯码（手动输入）
        "qr_value": urls[0] if urls else result["code"],
        "note": None if urls else "未发现局域网 IPv4，请确认设备与本机同网段后手动输入配对码",
    }


@router.post("/consume")
def consume_pairing_code(
    request: Request,
    response: Response,
    payload: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    """兑换配对码，签发设备令牌。

    同时写 HttpOnly xh_token cookie（移动端同源访问时后续请求自动携带），
    token 明文也在 body 返回，供 PWA 存 localStorage 走 Authorization Bearer。
    """
    # Host 头优先：starlette 的 url.hostname 跟随客户端 base_url 而非实际 Host，
    # 移动端经 LAN IP 访问时真实落点信息在 Host 头里
    host = (request.headers.get("host", "").split(":")[0].strip("[]")
            or request.url.hostname or "")
    try:
        result = get_pairing_service().consume_code(
            str(payload.get("code") or ""),
            str(payload.get("device_name") or "移动设备"),
            str(payload.get("platform") or "mobile-web"),
            host,
        )
    except PairingError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    response.set_cookie(
        "xh_token", result["token"],
        httponly=True, samesite="lax", secure=request.url.is_secure,
        max_age=30 * 24 * 3600,
    )
    return {"ok": True, **result}


@router.get("/devices")
def list_devices(request: Request) -> dict[str, Any]:
    return {"devices": get_pairing_service().list_devices(_user_id(request))}


@router.delete("/devices/{device_id}")
def revoke_device(device_id: int, request: Request) -> dict[str, Any]:
    ok = get_pairing_service().revoke_device(device_id, _user_id(request))
    if not ok:
        raise HTTPException(status_code=404, detail="设备不存在或已撤销")
    return {"ok": True, "revoked": device_id}
