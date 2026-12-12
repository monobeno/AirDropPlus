"""平台无关的剪贴板门面。

Windows 实现在 clipboard_win.py（Win32 API），
Linux 实现在 linux/clipboard_linux.py（wl-clipboard / xclip）。
server.py 只依赖本模块导出的 ClipboardType 与 ClipboardUtil，换平台不需要改服务端。
"""
import sys
from enum import Enum


class ClipboardType(Enum):
    TEXT = 'text'
    IMG = 'img'
    FILE = 'file'


if sys.platform == 'win32':
    from clipboard_win import ClipboardUtil as _Backend
else:
    from linux.clipboard_linux import ClipboardUtil as _Backend


class ClipboardUtil:
    """四个动作的薄封装，签名与 Windows 版完全一致。"""

    @staticmethod
    def get_text() -> tuple[bool, object]:
        return _Backend.get_text()

    @staticmethod
    def get_files() -> tuple[bool, object]:
        return _Backend.get_files()

    @staticmethod
    def set_text(text: str) -> tuple[bool, object]:
        return _Backend.set_text(text)

    @staticmethod
    def get_img_base64() -> tuple[bool, str]:
        return _Backend.get_img_base64()

    @staticmethod
    def capabilities(refresh: bool = False) -> dict:
        """供 TUI 展示剪贴板可用性；后端没实现时返回空字典。"""
        getter = getattr(_Backend, 'capabilities', None)
        if getter is None:
            return {}
        try:
            return getter(refresh=refresh)
        except TypeError:
            return getter()
