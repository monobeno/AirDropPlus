"""XDG 路径解析：配置、运行时、下载目录、autostart。

目标是「开箱即用」——不要求用户先建 ~/Downloads，
中文桌面（~/下载）也能正确识别。
"""
import os
import re
from pathlib import Path

APP_NAME = 'airdrop-plus'
USER_DIRS_FILE = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'user-dirs.dirs'


def config_home() -> Path:
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')


def state_home() -> Path:
    return Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local' / 'state')


def runtime_dir() -> Path:
    base = os.environ.get('XDG_RUNTIME_DIR')
    if base and os.path.isdir(base):
        return Path(base) / APP_NAME
    return Path('/tmp') / f'{APP_NAME}-{os.getuid()}'


def autostart_dir() -> Path:
    return config_home() / 'autostart'


def autostart_file() -> Path:
    return autostart_dir() / f'{APP_NAME}.desktop'


def state_file(name: str) -> Path:
    d = state_home() / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d / name


def _parse_user_dirs_download() -> str | None:
    """解析 ~/.config/user-dirs.dirs 里的 XDG_DOWNLOAD_DIR（中文系统常是 ~/下载）。"""
    try:
        text = USER_DIRS_FILE.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return None

    for line in text.splitlines():
        line = line.strip()
        if not line.startswith('XDG_DOWNLOAD_DIR'):
            continue
        match = re.match(r'XDG_DOWNLOAD_DIR\s*=\s*"(.*)"', line)
        if not match:
            continue
        raw = match.group(1).replace('$HOME', str(Path.home()))
        path = Path(raw)
        if path.is_dir():
            return str(path)
    return None


def default_download_dir(create: bool = True) -> str:
    """返回可用的下载目录；没有就创建一个。"""
    candidates: list[Path] = []

    parsed = _parse_user_dirs_download()
    if parsed:
        candidates.append(Path(parsed))

    home = Path.home()
    candidates.append(home / 'Downloads')
    candidates.append(home / '下载')

    for path in candidates:
        if path.is_dir():
            return str(path)

    target = candidates[0]
    if create:
        try:
            target.mkdir(parents=True, exist_ok=True)
            return str(target)
        except OSError:
            pass
    return str(home)


def ensure_dir(path: str) -> str:
    """确保目录存在，返回最终路径；无法创建时退回家目录。"""
    raw = (path or '').strip()
    if raw == '':
        return default_download_dir()
    p = Path(os.path.expanduser(os.path.expandvars(raw)))
    if p.is_dir():
        return str(p)
    try:
        p.mkdir(parents=True, exist_ok=True)
        return str(p)
    except OSError:
        return default_download_dir()


def open_path(path: str) -> bool:
    """用桌面默认程序打开文件或目录（Wayland 下走 xdg-open）。"""
    import subprocess

    target = os.path.expanduser(os.path.expandvars(str(path or '').strip()))
    if target == '' or not os.path.exists(target):
        return False
    if os.path.isfile(target):
        target = os.path.dirname(target) or target
    try:
        subprocess.Popen(
            ['xdg-open', target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False
