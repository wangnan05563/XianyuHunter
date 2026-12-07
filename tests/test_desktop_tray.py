"""T08594：桌面版系统托盘菜单与失败语义。"""
from __future__ import annotations

import sys
import threading
import time
import types

import pytest

from xianyu_hunter.desktop.tray import DesktopTray, MENU_OPEN, MENU_QUIT, TrayUnavailable


class _FakeMenuItem:
    def __init__(self, text, action, default=False):
        self.text = text
        self.action = action
        self.default = default


class _FakeMenu:
    def __init__(self, *items):
        self.items = items


class _FakeIcon:
    def __init__(self, name, image, tooltip, menu):
        self.name = name
        self.image = image
        self.tooltip = tooltip
        self.menu = menu
        self.visible = False
        self._stopped = threading.Event()

    def run(self, setup=None):
        self.visible = True
        if setup is not None:
            setup(self)
        self._stopped.wait(5)

    def stop(self):
        self._stopped.set()


def _fake_pystray() -> types.ModuleType:
    module = types.ModuleType("pystray")
    module.MenuItem = _FakeMenuItem
    module.Menu = _FakeMenu
    module.Icon = _FakeIcon
    return module


def test_tray_menu_has_open_and_quit_and_default_is_open(monkeypatch):
    monkeypatch.setitem(sys.modules, "pystray", _fake_pystray())
    monkeypatch.setattr(DesktopTray, "_load_image", lambda self: object())

    opened: list[bool] = []
    quit_called: list[bool] = []
    tray = DesktopTray(on_open=lambda: opened.append(True), on_quit=lambda: quit_called.append(True))
    seen: dict[str, object] = {}

    def drive_menu() -> None:
        # run() 在创建 Icon 后才进入消息循环；等它挂上再操作菜单
        for _ in range(200):
            if tray._icon is not None:
                break
            time.sleep(0.01)
        try:
            menu = tray._icon.menu
            seen["labels"] = [item.text for item in menu.items]
            seen["default"] = menu.items[0].default
            menu.items[0].action(None, None)
            menu.items[1].action(None, None)
        except BaseException as exc:  # noqa: BLE001 - 由主线程断言失败原因
            seen["error"] = exc

    driver = threading.Thread(target=drive_menu, daemon=True)
    driver.start()
    tray.run()

    assert "error" not in seen, seen.get("error")
    assert seen["labels"] == [MENU_OPEN, MENU_QUIT]
    assert seen["default"] is True
    assert opened == [True]
    assert quit_called == [True]

    tray.stop()


def test_missing_pystray_is_not_silently_ignored(monkeypatch):
    monkeypatch.delitem(sys.modules, "pystray", raising=False)
    real_import = __import__

    def fake_import(name, *args, **kwargs):
        if name == "pystray":
            raise ImportError("pystray not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", fake_import)
    tray = DesktopTray(on_open=lambda: None, on_quit=lambda: None)
    with pytest.raises(TrayUnavailable, match="pystray"):
        tray.run()
