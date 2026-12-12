"""systemd --user 常驻单元。

比 XDG autostart 强的地方：崩溃自动拉起（Restart=on-failure）、
日志进 journald（`journalctl --user -u airdrop-plus -f`）、可以 systemctl 管理。

注意：user service 默认拿不到 Wayland 会话变量，所以安装时把当前的
WAYLAND_DISPLAY / DISPLAY 写进单元，否则剪贴板会降级为不可用。
"""
import os
import shutil
import subprocess
import sys

from . import paths

UNIT_NAME = 'airdrop-plus.service'
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def unit_path():
    return paths.config_home() / 'systemd' / 'user' / UNIT_NAME


def available() -> bool:
    if shutil.which('systemctl') is None:
        return False
    return os.path.isdir(f'/run/user/{os.getuid()}/systemd')


def _session_env_lines() -> list[str]:
    lines = []
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR')
    if runtime_dir:
        lines.append(f'Environment=XDG_RUNTIME_DIR={runtime_dir}')
    wayland = os.environ.get('WAYLAND_DISPLAY')
    if wayland:
        lines.append(f'Environment=WAYLAND_DISPLAY={wayland}')
    display = os.environ.get('DISPLAY')
    if display:
        lines.append(f'Environment=DISPLAY={display}')
    return lines


def render_unit() -> str:
    python = sys.executable or '/usr/bin/python3'
    env_lines = _session_env_lines()
    env_block = '\n'.join(env_lines) + '\n' if env_lines else ''
    return f"""[Unit]
Description=AirDrop Plus (iPhone -> PC transfer, headless)
Documentation=file://{ROOT}/README-linux.md
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={ROOT}
{env_block}ExecStart="{python}" -m linux --headless
Restart=on-failure
RestartSec=3
SyslogIdentifier=airdrop-plus
# 文件描述符上限：多设备并发上传够用即可
LimitNOFILE=4096

[Install]
WantedBy=default.target
"""


def _systemctl(*args: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ['systemctl', '--user', *args],
            capture_output=True, text=True, timeout=20,
        )
        return proc.returncode, (proc.stdout or proc.stderr).strip()
    except Exception as exc:
        return 1, str(exc)


def is_installed() -> bool:
    return unit_path().is_file()


def is_active() -> bool:
    if not available():
        return False
    code, _ = _systemctl('is-active', '--quiet', UNIT_NAME)
    return code == 0


def is_enabled() -> bool:
    if not available():
        return False
    code, _ = _systemctl('is-enabled', '--quiet', UNIT_NAME)
    return code == 0


def install(start: bool = True) -> tuple[bool, str]:
    if not available():
        return False, '当前会话没有 systemd --user（可能是容器/无 systemd 环境）'

    target = unit_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(render_unit(), encoding='utf-8')
    os.chmod(tmp, 0o644)
    os.replace(tmp, target)

    _systemctl('daemon-reload')
    code, out = _systemctl('enable', UNIT_NAME)
    if code != 0:
        return False, f'enable 失败：{out}'
    if start:
        code, out = _systemctl('restart', UNIT_NAME)
        if code != 0:
            return False, f'启动失败：{out}'
    return True, str(target)


def uninstall() -> tuple[bool, str]:
    if not available():
        try:
            unit_path().unlink()
        except FileNotFoundError:
            pass
        return True, '已删除单元文件'

    _systemctl('disable', '--now', UNIT_NAME)
    try:
        unit_path().unlink()
    except FileNotFoundError:
        pass
    _systemctl('daemon-reload')
    return True, '已停止并移除 systemd 单元'


def status_text() -> str:
    if not available():
        return '不可用（无 systemd --user）'
    if not is_installed():
        return '未安装'
    state = '运行中' if is_active() else '已停止'
    enabled = '开机自启' if is_enabled() else '未设自启'
    return f'{state} · {enabled}'
