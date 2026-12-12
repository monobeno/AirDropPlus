"""Linux 桌面通知实现。

三级降级，任一级可用就工作：
1. D-Bus（org.freedesktop.Notifications，走 jeepney，纯 Python）—— 支持按钮、图片预览、就地替换
2. notify-send 子进程 —— 无按钮，但足够提示
3. 纯事件流 —— 写进 TUI / 日志，无桌面环境（SSH、systemd）时兜底

所有系统调用都在后台线程里跑，绝不阻塞 Flask 的请求线程。
"""
import os
import shutil
import subprocess
import threading
import time
from typing import Optional

from notifier_base import INotifier, LangMixin

from . import paths

APP_NAME = 'AirDrop Plus'
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ICON = os.path.join(_ROOT, 'static', 'icon.png')

_REPLACE_WINDOW_S = 8.0
_DEDUPE_WINDOW_S = 2.0


class _DBusBackend:
    """一条连接发通知，另一条连接监听按钮回调（避免读写互相阻塞）。"""

    def __init__(self, on_action=None):
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        self._new_method_call = new_method_call
        self._notify_addr = DBusAddress(
            '/org/freedesktop/Notifications',
            bus_name='org.freedesktop.Notifications',
            interface='org.freedesktop.Notifications',
        )
        self._send = open_dbus_connection(bus='SESSION')
        self._listen = open_dbus_connection(bus='SESSION')
        self._on_action = on_action
        self._lock = threading.Lock()
        self._actions: dict[int, dict] = {}

        bus_addr = DBusAddress(
            '/org/freedesktop/DBus',
            bus_name='org.freedesktop.DBus',
            interface='org.freedesktop.DBus',
        )
        match = new_method_call(
            bus_addr,
            'AddMatch',
            's',
            ("type='signal',interface='org.freedesktop.Notifications'",),
        )
        # 必须在启动监听线程之前拿到回复，否则回复会被监听循环吞掉
        self._listen.send_and_get_reply(match, timeout=3)

        self._thread = threading.Thread(
            target=self._listen_loop, name='AirDropPlus-DBus', daemon=True
        )
        self._thread.start()

    def _listen_loop(self):
        from jeepney import HeaderFields

        while True:
            try:
                msg = self._listen.receive()
            except Exception:
                return

            header = getattr(msg, 'header', None)
            if header is None:
                continue
            fields = getattr(header, 'fields', {}) or {}
            member = fields.get(HeaderFields.member)
            body = getattr(msg, 'body', ())

            if member == 'ActionInvoked' and len(body) >= 2:
                notif_id, key = int(body[0]), str(body[1])
                with self._lock:
                    plan = self._actions.get(notif_id) or {}
                handler = plan.get(key)
                if handler and self._on_action is not None:
                    self._on_action(handler)
            elif member == 'NotificationClosed' and len(body) >= 1:
                with self._lock:
                    self._actions.pop(int(body[0]), None)

    def notify(self, summary, body, icon='', actions=None, replaces_id=0,
               timeout_ms=5000, urgency=1) -> int:
        hints = {
            'urgency': ('y', int(urgency)),
            'category': ('s', 'transfer.complete'),
        }
        if icon:
            hints['image-path'] = ('s', icon)

        flat_actions: list[str] = []
        for key, label in (actions or []):
            flat_actions.extend([key, label])

        msg = self._new_method_call(
            self._notify_addr,
            'Notify',
            'susssasa{sv}i',
            (
                APP_NAME,
                int(replaces_id),
                icon or '',
                str(summary),
                str(body),
                flat_actions,
                hints,
                int(timeout_ms),
            ),
        )
        reply = self._send.send_and_get_reply(msg, timeout=3)
        return int(reply.body[0])

    def set_actions(self, notif_id: int, plan: dict):
        with self._lock:
            if len(self._actions) > 200:
                self._actions.clear()
            self._actions[notif_id] = plan

    def close(self, notif_id: int):
        try:
            msg = self._new_method_call(
                self._notify_addr, 'CloseNotification', 'u', (int(notif_id),)
            )
            self._send.send_and_get_reply(msg, timeout=2)
        except Exception:
            pass


class LinuxNotifier(LangMixin, INotifier):
    def __init__(self, language: str = 'zh', enabled: bool = True, bus=None,
                 prefer_dbus: bool = True):
        super().__init__(language=language)
        self.enabled = enabled
        self.bus = bus
        self._prefer_dbus = prefer_dbus
        self._lock = threading.Lock()
        self._backend: Optional[_DBusBackend] = None
        self._mode = 'off'
        self._last_id = 0
        self._last_ts = 0.0
        self._last_digest: tuple[str, str] | None = None
        self._last_digest_ts = 0.0
        self._pin_id = 0
        self._init_backend()

    # ---------- 初始化 / 降级 ----------

    def _init_backend(self):
        if not self.enabled:
            self._mode = 'off'
            return
        if not os.environ.get('DBUS_SESSION_BUS_ADDRESS'):
            self._mode = 'notify-send' if self._has_notify_send() else 'off'
            return
        if not self._prefer_dbus:
            self._mode = 'notify-send' if self._has_notify_send() else 'off'
            return
        try:
            self._backend = _DBusBackend(on_action=self._handle_action)
            self._mode = 'dbus'
        except Exception:
            self._backend = None
            self._mode = 'notify-send' if self._has_notify_send() else 'off'

    @staticmethod
    def _has_notify_send() -> bool:
        return shutil.which('notify-send') is not None and bool(
            os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')
        )

    @property
    def mode(self) -> str:
        return self._mode

    def set_enabled(self, enabled: bool) -> None:
        """运行时开关（TUI 的 n 键、--no-notify）。"""
        self.enabled = bool(enabled)
        if not enabled:
            self._mode = 'off'
        elif self._mode == 'off':
            self._init_backend()

    # ---------- 通知中心常驻条目 ----------

    def pin_status(self, summary: str, body: str, folder: str = '',
                   extra_actions: Optional[list] = None) -> bool:
        """在通知中心留一条不自动消失的常驻条目（没有托盘时的替代入口）。

        timeout=0 表示不超时，GNOME 会把它留在通知列表里，点开还能操作。
        """
        if self._mode == 'off':
            return False

        actions = [('open', self._t('打开文件夹', 'Open Folder'))]
        for key, label in (extra_actions or []):
            actions.append((key, label))
        plan = {'open': {'folder': folder}} if folder else {}

        if self._mode == 'dbus' and self._backend is not None:
            try:
                self._pin_id = self._backend.notify(
                    summary, body, icon=DEFAULT_ICON if os.path.isfile(DEFAULT_ICON) else '',
                    actions=actions, replaces_id=self._pin_id,
                    timeout_ms=0, urgency=0,
                )
                if plan:
                    self._backend.set_actions(self._pin_id, plan)
                return True
            except Exception:
                return False

        if self._mode == 'notify-send':
            # notify-send 的 -t 0 表示永不过期
            cmd = ['notify-send', '-a', APP_NAME, '-t', '0', '-u', 'low',
                   '-i', DEFAULT_ICON, summary, body]
            try:
                subprocess.run(cmd, timeout=2.0,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return True
            except Exception:
                return False
        return False

    def unpin_status(self) -> None:
        if self._pin_id and self._backend is not None:
            self._backend.close(self._pin_id)
        self._pin_id = 0

    def describe(self) -> str:
        if self._mode == 'dbus':
            return 'D-Bus 桌面通知'
        if self._mode == 'notify-send':
            return 'notify-send（无按钮）'
        return '仅终端事件（无桌面通知）'

    # ---------- 事件发布 ----------

    def _publish(self, kind: str, title: str, detail: str = '', level: str = 'info', **meta):
        if self.bus is not None:
            self.bus.publish(kind, title, detail, level, **meta)

    # ---------- 发送 ----------

    def _handle_action(self, action: dict):
        target = action.get('path') or action.get('folder')
        if target:
            paths.open_path(target)

    def _send(self, summary: str, body: str, icon: str = '',
              actions: Optional[list] = None, urgency: int = 1,
              timeout_ms: int = 6000, action_plan: Optional[dict] = None):
        """真正弹窗；任何异常都静默降级，绝不影响传输。"""
        if self._mode == 'off':
            return

        now = time.monotonic()
        digest = (summary, body)
        with self._lock:
            if digest == self._last_digest and (now - self._last_digest_ts) < _DEDUPE_WINDOW_S:
                return
            self._last_digest = digest
            self._last_digest_ts = now
            replace_id = self._last_id if (now - self._last_ts) < _REPLACE_WINDOW_S else 0

        if self._mode == 'dbus' and self._backend is not None:
            try:
                notif_id = self._backend.notify(
                    summary, body, icon=icon, actions=actions,
                    replaces_id=replace_id, timeout_ms=timeout_ms, urgency=urgency,
                )
                with self._lock:
                    self._last_id = notif_id
                    self._last_ts = now
                if action_plan:
                    self._backend.set_actions(notif_id, action_plan)
                return
            except Exception:
                # 服务端不存在 / 权限问题 -> 永久降级，避免每次请求都吃一次异常
                with self._lock:
                    self._last_id = 0
                self._mode = 'notify-send' if self._has_notify_send() else 'off'
                if self._mode == 'off':
                    return

        if self._mode == 'notify-send':
            cmd = ['notify-send', '-a', APP_NAME, '-t', str(max(timeout_ms, 2000))]
            if urgency >= 2:
                cmd += ['-u', 'critical']
            elif urgency <= 0:
                cmd += ['-u', 'low']
            if icon:
                cmd += ['-i', icon]
            cmd += [summary, body]
            try:
                subprocess.run(
                    cmd, timeout=2.0,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except Exception:
                self._mode = 'off'

    # ---------- INotifier ----------

    def notify(self, title: str, msg: str):
        title = str(title)
        msg = str(msg)
        self._publish('notify', title, msg)
        self._send(title, msg)

    def show_received_file(self, folder: str, filename: str, ori_filename: str) -> None:
        file_path = os.path.join(folder, filename) if folder else ''
        size = 0
        if file_path and os.path.isfile(file_path):
            try:
                size = os.path.getsize(file_path)
            except OSError:
                size = 0

        title = self._t('收到文件', 'Received File')
        body = f'{ori_filename}\n{_human_size(size)} · {folder}' if size else f'{ori_filename}\n{folder}'
        self._publish(
            'received_file', str(ori_filename), body,
            level='ok', path=file_path, folder=folder, size=size,
        )

        icon = file_path if _looks_like_image(file_path) else DEFAULT_ICON
        if not os.path.isfile(icon):
            icon = ''
        self._send(
            f'{title}: {ori_filename}', body, icon=icon,
            actions=[('open', self._t('打开文件夹', 'Open Folder'))],
            action_plan={'open': {'folder': folder, 'path': file_path}},
            timeout_ms=7000,
        )

    def show_received_files(self, folder: str, ori_filename_list: list):
        num_files = len(ori_filename_list)
        if num_files == 0:
            raise ValueError(self._t('文件数量不能为空', 'File list cannot be empty'))
        preview = ', '.join(str(x) for x in ori_filename_list[:6])
        if num_files > 6:
            preview += ' …'
        title = self._t(f'收到 {num_files} 个文件', f'Received {num_files} files')
        self._publish('received_files', title, preview, level='ok',
                      folder=folder, count=num_files)
        icon = DEFAULT_ICON if os.path.isfile(DEFAULT_ICON) else ''
        self._send(
            title, f'{preview}\n{folder}', icon=icon,
            actions=[('open', self._t('打开文件夹', 'Open Folder'))],
            action_plan={'open': {'folder': folder}},
            timeout_ms=7000,
        )

    def show_future_files(self, folder: Optional[str], filename_list: list, to_mobile: bool):
        num_files = len(filename_list)
        if num_files == 0:
            raise ValueError(self._t('文件数量不能为空', 'File list cannot be empty'))
        preview = ', '.join(str(x) for x in filename_list[:6])
        if num_files > 6:
            preview += ' …'
        if to_mobile:
            title = self._t(f'开始发送 {num_files} 个文件', f'Start sending {num_files} files')
        else:
            title = self._t(f'开始接收 {num_files} 个文件', f'Start receiving {num_files} files')
        self._publish('transfer_start', title, preview, level='info',
                      to_mobile=bool(to_mobile), count=num_files)
        self._send(title, preview, urgency=0, timeout_ms=3500)


def _human_size(size: int) -> str:
    value = float(max(size, 0))
    for unit in ('B', 'KB', 'MB', 'GB'):
        if value < 1024 or unit == 'GB':
            return f'{value:.0f} {unit}' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024
    return f'{value:.1f} GB'


_IMAGE_MAGIC = (
    (b'\x89PNG\r\n\x1a\n', 'png'),
    (b'\xff\xd8\xff', 'jpg'),
    (b'GIF87a', 'gif'),
    (b'GIF89a', 'gif'),
    (b'BM', 'bmp'),
    (b'II*\x00', 'tiff'),
    (b'MM\x00*', 'tiff'),
)


def _looks_like_image(path: str) -> bool:
    """只看文件头，不整文件读——通知缩略图判定要快。"""
    if not path or not os.path.isfile(path):
        return False
    try:
        with open(path, 'rb') as f:
            head = f.read(16)
    except OSError:
        return False
    if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
        return True
    return any(head.startswith(magic) for magic, _ in _IMAGE_MAGIC)


def create_notifier(basic: bool = True, language: str = 'zh', bus=None) -> INotifier:
    # 沿用 Windows 版的语义：basic_notifier=1 表示"旧式/简化通知"
    # 在 Linux 上就是"只用 notify-send，不要按钮"
    return LinuxNotifier(
        language=language,
        enabled=True,
        bus=bus,
        prefer_dbus=not basic,
    )
