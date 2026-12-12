"""开机自启门面：Windows 写注册表 Run 键，Linux 写 XDG autostart。"""
import sys

if sys.platform == 'win32':
    from startup_win import is_startup_enabled, set_startup_enabled
else:
    from linux.startup_linux import is_startup_enabled, set_startup_enabled

__all__ = ['is_startup_enabled', 'set_startup_enabled']
