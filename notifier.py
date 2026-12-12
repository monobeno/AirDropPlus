"""通知器门面：按平台选择实现。

Windows -> notifier_win.py（托盘 Toast）
Linux   -> linux/notifier_linux.py（D-Bus 桌面通知 + TUI 事件流）
"""
import sys

from notifier_base import INotifier, LangMixin

if sys.platform == 'win32':
    from notifier_win import BasicNotifier, Notifier, create_notifier
else:
    from linux.notifier_linux import LinuxNotifier, create_notifier

__all__ = [
    'INotifier',
    'LangMixin',
    'create_notifier',
]
