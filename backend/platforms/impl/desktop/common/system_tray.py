#!/usr/bin/env python3
"""
系统托盘管理
"""

import sys
import os
from typing import Any

import backend.globals
from backend.utils.logger import LogManager

class SystemTrayManager(LogManager):
    """系统托盘管理"""

    def __init__(self) -> None:
        super().__init__()

    def on_open(self, icon: Any = None, item: Any = None) -> None:
        """显示已隐藏的窗口"""
        if backend.globals.window:
            backend.globals.window.show()

    def on_exit(self, icon: Any, item: Any) -> None:
        """点击系统托盘菜单的彻底退出"""
        self.get_logger.info("开始从托盘菜单执行彻底退出流程...")

        # 隐藏并停止托盘
        try:
            if backend.globals.window:
                backend.globals.window.destroy()
            icon.visible = False
            icon.stop()
            self.get_logger.info("已向 Ubuntu 系统请求隐藏并关闭托盘")
            pid = os.getpid()
            self.get_logger.info(f"准备结束当前进程树，主进程PID: {pid}")

            self.service.force_kill_process_tree(pid)
            # 最后使用 os._exit 作为终极保障，确保程序退出
            os._exit(0)
        except Exception as e:
            self.get_logger.error(f"icon stop error: {e}")

    def start_app(self) -> None:
        try:
            from backend import start

            from PIL import Image
            from pystray import Icon, Menu, MenuItem
            from backend.utils import utils

            # 创建系统托盘，但不在主线程阻塞运行。
            # 图标缺失或托盘不可用时不能让应用起不来：退回「无托盘」模式，
            # 窗口关掉就退出，功能本身不受影响。
            icon = None
            try:
                image = Image.open(utils.get_app_icon())
                menu = Menu(MenuItem('打开 MoeTransfer', self.on_open, default=True),
                            MenuItem('彻底退出', self.on_exit))
                icon = Icon('MoeTransfer', image, menu=menu, title='MoeTransfer')
                icon.run_detached()
                backend.globals.tray_icon = icon
            except Exception as tray_error:
                self.get_logger.warning(f"系统托盘不可用，将以无托盘模式运行: {tray_error}")
                icon = None

            # 主线程运行 WebView（阻塞直到窗口被 destroy）
            start.start_app(self.service.start_keyboard)
            self.get_logger.info("WebView 已结束")

            # 走到这里说明窗口被销毁了（托盘「彻底退出」或移动端返回键）
            self.get_logger.info("正在清理托盘并退出程序...")
            if backend.globals.window:
                backend.globals.window.destroy()

            if icon is not None:
                icon.visible = False
                icon.stop()
                backend.globals.tray_icon = None

            self.service.icon_exit()

            self.get_logger.info("进程收尾，彻底退出")
            os._exit(0)

        except ImportError as e:
            self.get_logger.error(f"导入错误: {e}")
            sys.exit(1)
        except Exception as e:
            self.get_logger.error(f"启动应用失败: {e}")
            sys.exit(1)