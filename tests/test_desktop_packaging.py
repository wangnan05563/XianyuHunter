"""T08594：桌面版静默启动与托盘打包配置回归。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "xianyu-hunter.spec"
LAUNCHER = ROOT / "scripts" / "launcher.py"


def test_spec_runs_without_console_and_bundles_tray_icon() -> None:
    text = SPEC.read_text(encoding="utf-8")
    assert re.search(r"^\s*console=False\b", text, re.M), "桌面 exe 必须 console=False，否则会弹 CMD"
    assert "pystray._win32" in text, "spec 必须收集 pystray Windows 后端"
    assert "xianyu-hunter.ico" in text, "spec 必须把托盘图标打进 _MEIPASS/assets"


def test_launcher_defaults_to_tray_without_auto_opening_browser() -> None:
    tray_text = (ROOT / "backend" / "xianyu_hunter" / "desktop" / "tray.py").read_text(encoding="utf-8")
    launcher_text = LAUNCHER.read_text(encoding="utf-8")
    assert 'MENU_OPEN = "显示主界面"' in tray_text
    assert re.search(r'"--open-browser", action="store_true"', launcher_text)
    assert "if args.open_browser:" in launcher_text


def test_launcher_windowed_mode_redirects_stdio() -> None:
    text = LAUNCHER.read_text(encoding="utf-8")
    assert "_ensure_stdio()" in text
    assert "launcher.log" in text
    assert "MessageBoxW" in text
