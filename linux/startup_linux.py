"""开机自启：优先 systemd --user（能自动拉起、有日志），否则退回 XDG autostart。

TUI 依赖终端，不适合自动拉起，所以两种后端跑的都是 `--headless`。
"""
import os
import sys

from . import paths, systemd_linux

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICON = os.path.join(ROOT, 'static', 'icon.png')

_DESKTOP_TEMPLATE = """[Desktop Entry]
Type=Application
Name=AirDrop Plus
Name[zh_CN]=AirDrop Plus
Comment=Receive files and clipboard from iPhone over Wi-Fi
Exec={exec_line}
Path={work_dir}
Icon={icon}
Terminal=false
X-GNOME-Autostart-enabled=true
Hidden=false
"""


def _exec_line() -> str:
    python = sys.executable or 'python3'
    return f'"{python}" -m linux --headless'


def backend() -> str:
    """默认走 XDG autostart。

    原因：Wayland 的 seat/剪贴板只对「图形会话内」的进程可用，
    systemd --user 单元不在会话里，剪贴板会失效（文件传输不受影响）。
    所以 systemd 只在用户显式 `--install-service` 之后才接管。
    """
    if systemd_linux.is_installed():
        return 'systemd'
    return 'xdg'


def _xdg_file():
    return paths.autostart_file()


def _xdg_enabled() -> bool:
    return _xdg_file().is_file()


def _set_xdg(enabled: bool):
    target = _xdg_file()
    if not enabled:
        try:
            target.unlink()
        except FileNotFoundError:
            pass
        return
    paths.autostart_dir().mkdir(parents=True, exist_ok=True)
    content = _DESKTOP_TEMPLATE.format(
        exec_line=_exec_line(),
        work_dir=ROOT,
        icon=ICON if os.path.isfile(ICON) else '',
    )
    tmp = target.with_suffix('.tmp')
    tmp.write_text(content, encoding='utf-8')
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)


def is_startup_enabled() -> bool:
    if backend() == 'systemd':
        return systemd_linux.is_enabled() or systemd_linux.is_installed()
    return _xdg_enabled()


def set_startup_enabled(enabled: bool, entry_script: str | None = None) -> tuple[bool, str]:
    """返回 (是否成功, 说明)；失败信息会显示在 TUI 上，不静默。"""
    if not enabled:
        # 关就把两套都清掉，避免状态互相打架
        if systemd_linux.is_installed():
            systemd_linux.uninstall()
        try:
            _set_xdg(False)
        except OSError as exc:
            return False, str(exc)
        return True, '已关闭开机自启'

    if backend() == 'systemd':
        return systemd_linux.install(start=True)

    try:
        _set_xdg(True)
    except OSError as exc:
        return False, str(exc)
    return True, str(_xdg_file())


def describe() -> str:
    """给 TUI 显示的一行状态。"""
    if backend() == 'systemd':
        return f'systemd · {systemd_linux.status_text()}'
    return 'autostart · ' + ('开' if _xdg_enabled() else '关')
