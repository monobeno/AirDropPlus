"""Linux 入口：python -m linux [--headless] [选项]。

两种形态共用同一套服务骨架：
- TUI（默认）：终端界面，带状态/进度/事件/设置
- headless（--headless）：无界面常驻，给开机自启用
"""
import argparse
import configparser
import json
import os
import signal
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from config import Config  # noqa: E402
from notifier import create_notifier  # noqa: E402

from . import paths  # noqa: E402
from .events import EventBus  # noqa: E402
from .runtime import Runtime  # noqa: E402
from .single_instance import AlreadyRunning, SingleInstance  # noqa: E402

VERSION = '1.7-linux'

DEFAULT_CONFIG = """[config]
key = {key}
save_path =
port = {port}
basic_notifier = 0
startup_notify = 1
show_icon = 0
device_id =
auto_start = 0
language =
[info]
version = 1.7
"""


def _config_path() -> str:
    return os.path.join(ROOT, 'config', 'config.ini')


def ensure_config() -> str:
    """配置不存在就建一个（上游要求仓库自带 config.ini，这里做个兜底）。"""
    path = _config_path()
    if os.path.isfile(path):
        return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(DEFAULT_CONFIG.format(key='123456', port=53843))
    return path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='airdrop-plus',
        description='AirDrop Plus for Linux —— iPhone 与电脑之间传文件/剪贴板（终端界面）',
    )
    parser.add_argument('--headless', action='store_true', help='无界面常驻（给开机自启用）')
    parser.add_argument('--tray', action='store_true', help='托盘常驻（不可用时自动降级）')
    parser.add_argument('--pin-notification', action='store_true',
                        help='在通知中心留一条常驻条目')
    parser.add_argument('--port', type=int, help='临时指定端口（不写入配置）')
    parser.add_argument('--key', help='临时指定密钥（不写入配置）')
    parser.add_argument('--save-path', help='临时指定保存目录（不写入配置）')
    parser.add_argument('--ip', help='强制使用某个本机 IP 做广播')
    parser.add_argument('--no-notify', action='store_true', help='不弹系统通知')
    parser.add_argument('--stop', action='store_true', help='结束已在运行的实例')
    parser.add_argument('--status', action='store_true', help='以 JSON 打印运行状态')
    parser.add_argument('--install-service', action='store_true',
                        help='安装并启动 systemd --user 常驻服务')
    parser.add_argument('--uninstall-service', action='store_true',
                        help='停止并移除 systemd --user 常驻服务')
    parser.add_argument('--service-status', action='store_true', help='查看自启服务状态')
    parser.add_argument('--version', action='version', version=f'AirDrop Plus {VERSION}')
    return parser


def _apply_overrides(config, args) -> None:
    if args.port:
        config.port = int(args.port)
    if args.key:
        config.key = args.key
    if args.save_path:
        config.save_path = paths.ensure_dir(args.save_path)
    if args.ip:
        config.__dict__['forced_ip'] = args.ip


def _peek_save_path() -> str:
    """只读地看一眼配置里的保存目录——`--status` 不应该顺手生成 device_id 写盘。"""
    path = _config_path()
    if not os.path.isfile(path):
        return paths.default_download_dir(create=False)
    parser = configparser.ConfigParser()
    parser.read(path, encoding='utf-8')
    raw = (parser.get('config', 'save_path', fallback='') or '').strip()
    if raw:
        return os.path.expanduser(os.path.expandvars(raw))
    return paths.default_download_dir(create=False)


def _cmd_status() -> int:
    pid = SingleInstance.probe()
    print(json.dumps({
        'running': pid is not None,
        'pid': pid,
        'config': _config_path(),
        'save_path': _peek_save_path(),
        'version': VERSION,
    }, ensure_ascii=False))
    return 0 if pid else 1


def _cmd_stop() -> int:
    pid = SingleInstance.probe()
    if pid is None:
        print('没有正在运行的实例')
        return 0
    try:
        os.kill(pid, signal.SIGTERM)
        print(f'已发送停止信号：pid={pid}')
        return 0
    except OSError as exc:
        print(f'停止失败：{exc}')
        return 1


def _cmd_service(action: str) -> int:
    from . import systemd_linux

    if action == 'status':
        print(json.dumps({
            'available': systemd_linux.available(),
            'installed': systemd_linux.is_installed(),
            'enabled': systemd_linux.is_enabled(),
            'active': systemd_linux.is_active(),
            'unit': str(systemd_linux.unit_path()),
            'summary': systemd_linux.status_text(),
        }, ensure_ascii=False))
        return 0

    if not systemd_linux.available():
        print('当前会话没有 systemd --user，无法安装常驻服务。\n'
              '可改用 TUI 设置里的「开机自启」（XDG autostart）。', file=sys.stderr)
        return 2

    if action == 'install':
        ok, msg = systemd_linux.install(start=True)
    else:
        ok, msg = systemd_linux.uninstall()

    print(('✅ ' if ok else '❌ ') + msg, file=sys.stdout if ok else sys.stderr)
    if ok and action == 'install':
        print('查看日志：journalctl --user -u airdrop-plus -f', flush=True)
        print('⚠️  systemd 服务不在图形会话内：Wayland 剪贴板会不可用（收文件、通知、mDNS 正常）。',
              flush=True)
        print('   需要剪贴板请改回桌面自启：TUI 里按 s 打开自启开关即可。', flush=True)
    return 0 if ok else 1


def _run_tray(config, notifier, runtime, bus) -> int:
    from . import tray

    ok, reason = tray.available()
    if not ok:
        print(f'托盘不可用：{reason}', file=sys.stderr)
        print('已降级为无界面常驻 + 通知中心条目。', file=sys.stderr)
        notifier.pin_status(
            'AirDrop Plus 运行中（无托盘）',
            f"{runtime.status()['url']}\n{config.save_path}",
            folder=config.save_path,
        )
        return _run_headless(config, notifier, runtime, bus, pin=False)

    runtime.start()
    app = tray.TrayApp(config, runtime, notifier, bus)
    return app.run()


def _run_headless(config, notifier, runtime, bus, pin: bool = False) -> int:
    def print_event(event):
        # 进度事件太密，无界面模式只报"完成"那一条
        if event.kind == 'progress':
            if event.meta.get('phase') != 'done':
                return
            size = int(event.meta.get('written') or 0)
            arrow = '↓' if event.meta.get('direction') == 'down' else '↑'
            print(f'{event.clock()} [ok] {arrow} {event.title}  {size} 字节', flush=True)
            return
        print(
            f'{event.clock()} [{event.level}] {event.title}'
            + (f'  {event.detail}' if event.detail else ''),
            flush=True,
        )

    bus.subscribe(print_event)
    runtime.start()

    from clipboard import ClipboardUtil

    clip = ClipboardUtil.capabilities()
    clip_ok = bool(clip.get('backend') and clip.get('text'))
    clip_label = f'{clip.get("backend")}' if clip_ok else '不可用'
    print(
        f'通知：{notifier.describe()}  |  剪贴板：{clip_label}  |  '
        f'保存至：{config.save_path}',
        flush=True,
    )
    if not clip_ok:
        print(f'提示：{clip.get("reason") or "剪贴板不可用"}', flush=True)

    if pin:
        notifier.pin_status(
            'AirDrop Plus 运行中',
            f"{runtime.status()['url']}\n{config.save_path}",
            folder=config.save_path,
        )

    stopping = {'flag': False}

    def _handle(signum, frame):
        stopping['flag'] = True

    signal.signal(signal.SIGINT, _handle)
    signal.signal(signal.SIGTERM, _handle)

    if config.startup_notify:
        status = runtime.status()
        notifier.notify(
            'AirDrop Plus 已启动',
            f'{status["url"]}\n保存到 {status["save_path"]}',
        )

    while not stopping['flag']:
        time.sleep(0.5)

    runtime.stop()
    try:
        notifier.unpin_status()
    except Exception:
        pass
    print('已停止', flush=True)
    return 0


def _run_tui(config, notifier, runtime, bus, pin: bool = False) -> int:
    try:
        from .tui import AirDropTUI
    except ImportError as exc:
        print(f'终端界面依赖缺失：{exc}\n请执行：pip install -r requirements-linux.txt\n'
              f'或先用无界面模式：python -m linux --headless', file=sys.stderr)
        return 2

    app = AirDropTUI(config, notifier, runtime, bus, pin=pin)
    app.run()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.status:
        return _cmd_status()
    if args.stop:
        return _cmd_stop()
    if args.service_status:
        return _cmd_service('status')
    if args.install_service:
        return _cmd_service('install')
    if args.uninstall_service:
        return _cmd_service('uninstall')

    config = Config(ensure_config())
    _apply_overrides(config, args)
    config.save_path = paths.ensure_dir(config.save_path)

    lock = SingleInstance()
    try:
        lock.acquire()
    except AlreadyRunning as exc:
        print(f'{exc}\n如需结束：python -m linux --stop', file=sys.stderr)
        return 1

    bus = EventBus()
    notifier = create_notifier(config.basic_notifier, config.language, bus=bus)
    if args.no_notify:
        notifier.set_enabled(False)

    runtime = Runtime(config, notifier, bus, ip=args.ip)

    try:
        if args.tray:
            return _run_tray(config, notifier, runtime, bus)
        if args.headless:
            return _run_headless(config, notifier, runtime, bus, pin=args.pin_notification)
        return _run_tui(config, notifier, runtime, bus, pin=args.pin_notification)
    finally:
        runtime.stop()
        lock.release()


if __name__ == '__main__':
    sys.exit(main())
