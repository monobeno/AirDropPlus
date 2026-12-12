"""托盘常驻入口（StatusNotifierItem）。

用 pystray + AyatanaAppIndicator3 注册到桌面托盘区；
GNOME 需要 `ubuntu-appindicators` 扩展在跑（它会提供 org.kde.StatusNotifierWatcher）。
没有托盘时调用方应退回「通知中心常驻条目」（notifier.pin_status）。

注意：GTK/AppIndicator 的主循环必须在主线程，所以本模块的 run() 是阻塞的，
HTTP 服务与 mDNS 已经在守护线程里跑。
"""
import os
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICON = os.path.join(ROOT, 'static', 'icon.png')

WATCHER = 'org.kde.StatusNotifierWatcher'


def _watcher_present() -> bool:
    """查托盘监听服务在不在（GNOME/KDE 都由它收 StatusNotifierItem）。"""
    try:
        from jeepney.bus_messages import message_bus
        from jeepney.io.blocking import open_dbus_connection

        conn = open_dbus_connection(bus='SESSION')
        try:
            reply = conn.send_and_get_reply(message_bus.NameHasOwner(WATCHER), timeout=2)
            return bool(reply.body[0])
        finally:
            conn.close()
    except Exception:
        pass

    import shutil
    import subprocess

    if shutil.which('gdbus'):
        try:
            out = subprocess.run(
                ['gdbus', 'call', '--session', '--dest', 'org.freedesktop.DBus',
                 '--object-path', '/org/freedesktop/DBus', '--method',
                 'org.freedesktop.DBus.NameHasOwner', WATCHER],
                capture_output=True, text=True, timeout=3,
            )
            return 'true' in (out.stdout or '')
        except Exception:
            return False
    return False


def available() -> tuple[bool, str]:
    try:
        import pystray  # noqa: F401
        from PIL import Image  # noqa: F401
    except Exception as exc:
        return False, f'缺少 pystray / Pillow：{exc}'

    try:
        import gi

        try:
            gi.require_version('AyatanaAppIndicator3', '0.1')
        except Exception:
            gi.require_version('AppIndicator3', '0.1')
    except Exception as exc:
        return False, (
            '缺少 GTK/AppIndicator 绑定（gi）：'
            '请用 --system-site-packages 建虚拟环境，或安装 python3-gi gir1.2-ayatanaappindicator3-0.1'
        )

    if not _watcher_present():
        return False, (
            '当前桌面没有托盘宿主。GNOME 需启用扩展：'
            'gnome-extensions enable ubuntu-appindicators@ubuntu.com（然后注销重登）'
        )
    return True, 'StatusNotifierItem'


class TrayApp:
    def __init__(self, config, runtime, notifier, bus):
        self.config = config
        self.runtime = runtime
        self.notifier = notifier
        self.bus = bus
        self._icon = None
        self._stopped = threading.Event()

    # ---------- 菜单动作 ----------

    def _status_text(self, _item=None) -> str:
        status = self.runtime.status()
        return f"{status['device_id']} · {status['received_files']} 个文件"

    def _open_dir(self, _icon=None, _item=None):
        from . import paths

        lines = [f'目录：{self.config.save_path}']
        if self.notifier.mode == 'off':
            lines.append('通知：已关闭')
        self.notifier.pin_status(
            'AirDrop Plus 运行中',
            f"{self.runtime.status()['url']}\n{self.config.save_path}",
            folder=self.config.save_path,
        )
        paths.open_path(self.config.save_path)

    def _copy_url(self, _icon=None, _item=None):
        from clipboard import ClipboardUtil

        url = self.runtime.status()['url']
        ok, _err = ClipboardUtil.set_text(url)
        self.bus.publish('ui', '已复制访问地址' if ok else '复制失败', url,
                         level='ok' if ok else 'warn')

    def _toggle_notify(self, _icon=None, _item=None):
        self.notifier.set_enabled(self.notifier.mode == 'off')
        self.bus.publish('ui', '桌面通知已' + ('开启' if self.notifier.mode != 'off' else '关闭'),
                         '', level='info')

    def _quit(self, icon=None, _item=None):
        self._stopped.set()
        self.runtime.stop()
        try:
            self.notifier.unpin_status()
        except Exception:
            pass
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass

    # ---------- 生命周期 ----------

    def _watch_events(self, icon):
        """收到文件时更新托盘标题，让用户不打开窗口也能看到动静。"""
        def on_event(event):
            if event.kind not in ('received_file', 'received_files', 'mdns_fail', 'service_restart'):
                return
            try:
                status = self.runtime.status()
                icon.title = f"AirDrop Plus · {status['received_files']} 个文件"
            except Exception:
                pass

        self.bus.subscribe(on_event)

    def run(self) -> int:
        from PIL import Image
        from pystray import Icon, Menu, MenuItem

        image = Image.open(ICON) if os.path.isfile(ICON) else Image.new('RGB', (64, 64), (30, 144, 255))

        menu = Menu(
            MenuItem(self._status_text, None, enabled=False),
            Menu.SEPARATOR,
            MenuItem('打开保存目录', self._open_dir, default=True),
            MenuItem('复制访问地址', self._copy_url),
            MenuItem('桌面通知', self._toggle_notify,
                     checked=lambda _item: self.notifier.mode != 'off'),
            Menu.SEPARATOR,
            MenuItem('退出', self._quit),
        )

        self._icon = Icon('airdrop-plus', image, 'AirDrop Plus', menu)
        self._watch_events(self._icon)
        self.notifier.pin_status(
            'AirDrop Plus 运行中',
            f"{self.runtime.status()['url']}\n{self.config.save_path}",
            folder=self.config.save_path,
        )

        try:
            self._icon.run()
        finally:
            self.runtime.stop()
        return 0
