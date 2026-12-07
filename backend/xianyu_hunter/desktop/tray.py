"""Windows 系统托盘集成。

打包版 ``xianyu-hunter.exe`` 使用 ``console=False`` 静默运行，托盘是用户唯一可见的
入口：右键菜单提供「显示主界面」和「退出」。因此托盘不是可选装饰，启动失败必须
让启动器显式报错，避免留下一个既没有窗口、也没有退出入口的后台进程。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Callable

MENU_OPEN = "显示主界面"
MENU_QUIT = "退出"
TRAY_TOOLTIP = "闲鱼猎人 - 后台运行"


class TrayUnavailable(RuntimeError):
    """托盘依赖缺失或初始化失败。"""


class DesktopTray:
    """在主线程运行 pystray 图标，并转发菜单动作。"""

    def __init__(
        self,
        *,
        on_open: Callable[[], None],
        on_quit: Callable[[], None],
        icon_path: Path | None = None,
        tooltip: str = TRAY_TOOLTIP,
    ) -> None:
        self._on_open = on_open
        self._on_quit = on_quit
        self._icon_path = icon_path
        self._tooltip = tooltip
        self._icon = None
        self._stopped = threading.Event()
        self._ready = threading.Event()
        self._error: BaseException | None = None

    def run(self, ready_timeout: float = 10.0) -> None:
        """在当前（主）线程运行托盘消息循环，直到用户选择退出。

        pystray 的 ``Icon.run`` 在 Windows 上必须由主线程调用；放到后台线程会
        出现托盘图标创建失败、菜单无响应的问题（T08594 实测）。
        """
        try:
            import pystray
        except ImportError as exc:  # 打包版缺依赖 = 不可用，不能静默降级
            raise TrayUnavailable("缺少系统托盘依赖 pystray，请重新安装完整版") from exc

        image = self._load_image()
        menu = pystray.Menu(
            pystray.MenuItem(MENU_OPEN, self._handle_open, default=True),
            pystray.MenuItem(MENU_QUIT, self._handle_quit),
        )
        self._icon = pystray.Icon("XianyuHunter", image, self._tooltip, menu)
        watchdog = threading.Thread(
            target=self._watch_ready,
            args=(ready_timeout,),
            name="xh-tray-ready",
            daemon=True,
        )
        watchdog.start()
        try:
            self._icon.run()
        except TrayUnavailable:
            raise
        except KeyboardInterrupt:
            raise
        except BaseException as exc:  # noqa: BLE001 - 统一转为可展示的启动错误
            raise TrayUnavailable(f"系统托盘消息循环异常：{exc}") from exc
        finally:
            self._ready.set()
            self._stopped.set()
        if self._error is not None:
            raise self._error

    def _watch_ready(self, timeout: float) -> None:
        """防止 pystray 在无桌面/消息循环异常时静默卡死主线程。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            icon = self._icon
            if icon is not None and getattr(icon, "visible", False):
                self._ready.set()
                return
            time.sleep(0.05)
        if not self._ready.is_set():
            self._error = TrayUnavailable(f"系统托盘图标 {timeout:g} 秒内未显示")
            self.stop()

    def stop(self) -> None:
        """停止托盘图标；可从菜单回调或主线程调用。"""
        icon = self._icon
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                # 退出路径不能让托盘异常阻断服务关闭
                pass
        self._stopped.wait(timeout=2)

    def _handle_open(self, icon=None, item=None) -> None:
        self._on_open()

    def _handle_quit(self, icon=None, item=None) -> None:
        # 菜单回调运行在托盘消息循环线程：这里只投递停止消息，不能等待 _stopped，
        # 否则会等自己退出而卡满 2 秒。
        target = self._icon
        if target is not None:
            try:
                target.stop()
            except Exception:
                pass
        self._on_quit()

    def _load_image(self):
        try:
            from PIL import Image, ImageDraw
        except ImportError as exc:
            raise TrayUnavailable("缺少系统托盘依赖 Pillow，请重新安装完整版") from exc

        if self._icon_path is not None and self._icon_path.is_file():
            try:
                with Image.open(self._icon_path) as image:
                    return image.copy()
            except Exception:
                # 图标文件损坏时用运行时绘制图标兜底，不阻断启动
                pass

        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse((4, 4, 60, 60), fill=(226, 6, 19, 255))
        for x, y in [(32, 18), (20, 40), (44, 40)]:
            draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=(255, 255, 255, 255))
        return image
