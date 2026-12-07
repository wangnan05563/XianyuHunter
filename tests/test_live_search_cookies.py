"""实时搜索登录 Cookie 完整性检查测试"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from xianyu_hunter.web.middleware.exception_handler import (
    CodedHTTPException,
    http_exception_handler,
)
from xianyu_hunter.web.routes.api_task_links import (
    _check_live_cookies_safely,
    _ensure_live_search_cookies,
    _get_browser_cookies_by_name,
    _inject_cookies_from_json,
    _load_pw_cookies_from_json,
    _missing_live_search_cookie_names,
    _raise_live_cookie_errors,
)


def _login_cookie_list(values: dict[str, str] | None = None) -> list[dict]:
    """构造一份可被 CookieStore 解析的真实登录 Cookie 列表"""
    values = values or {
        "cookie2": "a" * 32,
        "sgcookie": "s" * 24,
        "unb": "1234567890",
        "_m_h5_tk": "b" * 32 + "_1700000000000",
    }
    return [
        {
            "name": name,
            "value": value,
            "domain": ".goofish.com",
            "path": "/",
            "expires": 4102444800,
        }
        for name, value in values.items()
    ]


class TestLoadPwCookiesFallback:
    """T08591：实时搜索与右上角健康检查共用三段 Cookie 回退链"""

    def test_falls_back_to_last_login_when_user_file_missing(self, tmp_path, monkeypatch):
        """用户专属文件为空时，应读取 last_login_cookies.json，而不是直接判未登录"""
        store = MagicMock()
        store._read_json.return_value = None
        (tmp_path / "last_login_cookies.json").write_text(
            json.dumps(_login_cookie_list()), encoding="utf-8",
        )
        monkeypatch.setattr(
            "xianyu_hunter.web.services.cookie_store.get_cookie_store", lambda: store,
        )
        monkeypatch.setattr(
            "xianyu_hunter.web.services.cookie_status.get_data_dir", lambda: tmp_path,
        )

        pw_cookies, identity_values = _load_pw_cookies_from_json("user-a")

        assert {c["name"] for c in pw_cookies} >= {"cookie2", "sgcookie", "unb"}
        # _m_h5_tk 属于 MTOP 运行时令牌，按设计不注入浏览器
        assert "_m_h5_tk" not in {c["name"] for c in pw_cookies}
        assert identity_values["unb"] == "1234567890"

    def test_user_file_wins_over_last_login(self, tmp_path, monkeypatch):
        """用户专属文件存在时必须优先，避免被公共遗留文件覆盖"""
        own = _login_cookie_list({
            "cookie2": "b" * 32,
            "sgcookie": "o" * 24,
            "unb": "9876543210",
        })
        store = MagicMock()
        store._read_json.side_effect = lambda user_id="default": (
            {"cookies": own} if user_id == "user-a" else None
        )
        (tmp_path / "last_login_cookies.json").write_text(
            json.dumps(_login_cookie_list()), encoding="utf-8",
        )
        monkeypatch.setattr(
            "xianyu_hunter.web.services.cookie_store.get_cookie_store", lambda: store,
        )
        monkeypatch.setattr(
            "xianyu_hunter.web.services.cookie_status.get_data_dir", lambda: tmp_path,
        )

        _, identity_values = _load_pw_cookies_from_json("user-a")

        assert identity_values["unb"] == "9876543210"
        assert identity_values["cookie2"] == "b" * 32

    def test_falls_back_to_default_file(self, tmp_path, monkeypatch):
        """单用户迁移场景：用户文件与 last_login 都没有时，仍可读 cookies_default.json"""
        default = _login_cookie_list()
        store = MagicMock()
        store._read_json.side_effect = lambda user_id="default": (
            {"cookies": default} if user_id == "default" else None
        )
        monkeypatch.setattr(
            "xianyu_hunter.web.services.cookie_store.get_cookie_store", lambda: store,
        )
        monkeypatch.setattr(
            "xianyu_hunter.web.services.cookie_status.get_data_dir", lambda: tmp_path,
        )

        _, identity_values = _load_pw_cookies_from_json("user-a")

        assert identity_values["unb"] == "1234567890"


def test_live_search_cookie_check_passes_with_required_identity_cookies() -> None:
    names = {"cookie2", "sgcookie", "unb", "_m_h5_tk"}

    assert _missing_live_search_cookie_names(names) == []


def test_live_search_cookie_check_reports_missing_identity_cookies() -> None:
    names = {"cookie2", "_m_h5_tk", "_tb_token_"}

    assert _missing_live_search_cookie_names(names) == ["sgcookie", "unb"]


# ============== Fix A: ensure_alive 前置检查 ==============


class TestGetBrowserCookiesEnsureAlive:
    """_get_browser_cookies_by_name 调用 ensure_alive 测试"""

    @pytest.mark.asyncio
    async def test_calls_ensure_alive_before_get_cookies(self):
        """get_cookies 前应先调用 ensure_alive"""
        container = MagicMock()
        container.browser = MagicMock()
        container.browser.ensure_alive = AsyncMock(return_value=True)
        container.browser.get_cookies = AsyncMock(return_value=[
            {"name": "unb", "value": "12345678"},
        ])

        result = await _get_browser_cookies_by_name(container)

        container.browser.ensure_alive.assert_awaited_once()
        container.browser.get_cookies.assert_awaited_once()
        assert "unb" in result

    @pytest.mark.asyncio
    async def test_returns_empty_when_ensure_alive_fails(self):
        """ensure_alive 失败时应返回空字典，不调用 get_cookies"""
        container = MagicMock()
        container.browser = MagicMock()
        container.browser.ensure_alive = AsyncMock(return_value=False)
        container.browser.get_cookies = AsyncMock()

        result = await _get_browser_cookies_by_name(container)

        assert result == {}
        container.browser.ensure_alive.assert_awaited_once()
        container.browser.get_cookies.assert_not_called()


class TestInjectCookiesEnsureAlive:
    """_inject_cookies_from_json 调用 ensure_alive 测试"""

    @pytest.mark.asyncio
    async def test_calls_ensure_alive_before_add_cookies(self):
        """add_cookies 前应先调用 ensure_alive"""
        container = MagicMock()
        container.browser = MagicMock()
        container.browser.ensure_alive = AsyncMock(return_value=True)
        container.browser.add_cookies = AsyncMock(return_value=True)

        result = await _inject_cookies_from_json(
            container, [{"name": "unb", "value": "12345678"}],
            missing=["unb"], expired=[], stale=[],
        )

        assert result is True
        container.browser.ensure_alive.assert_awaited_once()
        container.browser.add_cookies.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_returns_false_when_ensure_alive_fails(self):
        """ensure_alive 失败时应返回 False，不调用 add_cookies"""
        container = MagicMock()
        container.browser = MagicMock()
        container.browser.ensure_alive = AsyncMock(return_value=False)
        container.browser.add_cookies = AsyncMock()

        result = await _inject_cookies_from_json(
            container, [{"name": "unb", "value": "12345678"}],
            missing=["unb"], expired=[], stale=[],
        )

        assert result is False
        container.browser.ensure_alive.assert_awaited_once()
        container.browser.add_cookies.assert_not_called()


# ============== Fix C: 二次 cookie 完整性检查 ==============


class TestEnsureLiveSearchCookiesBrowserUnavailable:
    """_ensure_live_search_cookies 浏览器不可用时抛 503 而非 403/440（Fix C）"""

    @pytest.mark.asyncio
    async def test_raises_503_when_browser_unavailable_but_json_has_cookies(self):
        """浏览器不可用但 JSON 持有 cookie 时应抛 503（浏览器不可用）而非 403（未登录）

        场景：ensure_alive 重启失败 → get_cookies 返回空 → 所有 cookie 误判 missing
        → 但 JSON 中持有这些 cookie → 应识别为浏览器不可用而非未登录
        """
        from xianyu_hunter.web.routes.api_task_links import _ensure_live_search_cookies

        container = MagicMock()
        container.browser = MagicMock()
        # ensure_alive 失败（重启失败）
        container.browser.ensure_alive = AsyncMock(return_value=False)
        # get_cookies 返回空（浏览器不可用）
        container.browser.get_cookies = AsyncMock(return_value=[])
        container.browser.add_cookies = AsyncMock(return_value=False)
        container.collector = MagicMock()
        container.collector.should_reset_m5tk = MagicMock(return_value=False)

        # _load_pw_cookies_from_json 返回 JSON 中持有 cookie
        json_identity_values = {"unb": "12345678", "cookie2": "abc"}
        pw_cookies = [{"name": "unb", "value": "12345678"}]

        with patch(
            "xianyu_hunter.web.routes.api_task_links._load_pw_cookies_from_json",
            return_value=(pw_cookies, json_identity_values),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await _ensure_live_search_cookies(container)

            assert exc_info.value.status_code == 503
            assert "浏览器不可用" in exc_info.value.detail
            assert exc_info.value.code == "browser_unavailable"

    @pytest.mark.asyncio
    async def test_raises_403_when_json_also_missing_cookies(self):
        """JSON 中也没有 cookie 时应抛 403（真正未登录）而非 503

        场景：浏览器不可用 + JSON 也无 cookie → 真正未登录，抛 403
        """
        from xianyu_hunter.web.routes.api_task_links import _ensure_live_search_cookies

        container = MagicMock()
        container.browser = MagicMock()
        container.browser.ensure_alive = AsyncMock(return_value=False)
        container.browser.get_cookies = AsyncMock(return_value=[])
        container.browser.add_cookies = AsyncMock(return_value=False)
        container.collector = MagicMock()
        container.collector.should_reset_m5tk = MagicMock(return_value=False)

        # JSON 中也无 cookie（空字典）
        json_identity_values = {}
        pw_cookies = []

        with patch(
            "xianyu_hunter.web.routes.api_task_links._load_pw_cookies_from_json",
            return_value=(pw_cookies, json_identity_values),
        ):
            with pytest.raises(HTTPException) as exc_info:
                await _ensure_live_search_cookies(container)

            # JSON 无 cookie 时不走 503 分支，走 _raise_live_cookie_errors 的 403
            assert exc_info.value.status_code == 403
            assert exc_info.value.code == "cookie_missing"


# ============== T02660: 结构化错误码 ==============


class TestCodedCookieErrors:
    """440/403 登录态错误携带机器可读 code，detail 仍是人话文案"""

    def test_expired_raises_coded_440(self):
        with pytest.raises(CodedHTTPException) as exc_info:
            _raise_live_cookie_errors([], ["cookie2"], [])
        assert exc_info.value.status_code == 440
        assert exc_info.value.code == "cookie_expired"
        assert isinstance(exc_info.value.detail, str) and "已过期" in exc_info.value.detail

    def test_stale_raises_coded_440(self):
        with pytest.raises(CodedHTTPException) as exc_info:
            _raise_live_cookie_errors([], [], ["unb"])
        assert exc_info.value.status_code == 440
        assert exc_info.value.code == "cookie_stale"
        assert isinstance(exc_info.value.detail, str) and "未刷新" in exc_info.value.detail

    def test_missing_raises_coded_403(self):
        with pytest.raises(CodedHTTPException) as exc_info:
            _raise_live_cookie_errors(["sgcookie"], [], [])
        assert exc_info.value.status_code == 403
        assert exc_info.value.code == "cookie_missing"
        assert isinstance(exc_info.value.detail, str) and "不完整" in exc_info.value.detail

    def test_handler_exposes_code_and_keeps_detail_string(self):
        request = MagicMock()
        request.url.path = "/api/tasks/t1/links/live"

        coded = http_exception_handler(
            request, CodedHTTPException(440, detail="已过期", code="cookie_expired"),
        )
        assert json.loads(coded.body) == {"detail": "已过期", "code": "cookie_expired"}

        # 未携带 code 的普通 HTTPException 契约不变
        plain = http_exception_handler(request, HTTPException(status_code=404, detail="x"))
        assert json.loads(plain.body) == {"detail": "x"}

    @pytest.mark.asyncio
    async def test_sync_failure_after_injection_raises_cookie_sync_failed(self):
        """注入成功但仍读不到 Cookie → 503 cookie_sync_failed（需重新登录）"""
        container = MagicMock()
        container.browser = MagicMock()
        container.browser.ensure_alive = AsyncMock(return_value=True)
        container.browser.get_cookies = AsyncMock(return_value=[])
        container.browser.add_cookies = AsyncMock(return_value=True)
        container.collector = MagicMock()
        container.collector.should_reset_m5tk = MagicMock(return_value=False)

        with patch(
            "xianyu_hunter.web.routes.api_task_links._load_pw_cookies_from_json",
            return_value=(
                [{"name": "unb", "value": "12345678"}],
                {"unb": "12345678", "cookie2": "abc"},
            ),
        ), patch(
            "xianyu_hunter.modules.login_orchestrator.sync_cookie_layers_from_json",
            MagicMock(),
        ):
            with pytest.raises(CodedHTTPException) as exc_info:
                await _ensure_live_search_cookies(container)

        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "cookie_sync_failed"
        assert "同步失败" in exc_info.value.detail

    @pytest.mark.asyncio
    async def test_sse_cookie_error_event_carries_code(self):
        """SSE 通道同样透传 code，前端不必再猜中文文案"""
        inflight = asyncio.Event()
        error = CodedHTTPException(440, detail="已过期", code="cookie_expired")
        with patch(
            "xianyu_hunter.web.routes.api_task_links._ensure_live_search_cookies",
            side_effect=error,
        ):
            event = await _check_live_cookies_safely(MagicMock(), "t1", inflight)

        assert event == {
            "stage": "error", "detail": "已过期", "status": 440, "code": "cookie_expired",
        }
        assert inflight.is_set()
