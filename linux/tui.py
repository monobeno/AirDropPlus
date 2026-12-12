"""Textual 终端界面。

性能要点：
- 服务端事件先进 EventBus，UI 每 250ms 批量消费一次，不在请求线程里碰 UI
- 状态与进度合并成一次 render，避免多个 widget 各自刷新
- 进度按 100ms 节流上报（见 server_linux.py），长列表只保留最近 6 条
"""
import time

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Header, Input, Label, RichLog, Static, Switch

from clipboard import ClipboardUtil

from . import paths, startup_linux
from .events import EventBus
from .notifier_linux import LinuxNotifier, _human_size
from .runtime import Runtime

REFRESH_S = 0.25
TRANSFER_TTL_S = 4.0
BAR_WIDTH = 20


class SettingsScreen(ModalScreen[bool]):
    BINDINGS = [Binding('escape', 'dismiss(False)', '取消')]

    def __init__(self, config):
        super().__init__()
        self.config = config

    def compose(self) -> ComposeResult:
        with Vertical(id='settings-box'):
            yield Label('设置（端口/密钥修改后需重启生效）', id='settings-title')
            yield Label('访问密钥（须与 iPhone 快捷指令一致）')
            yield Input(value=self.config.key, id='input-key')
            yield Label('端口')
            yield Input(value=str(self.config.port), id='input-port', type='integer')
            yield Label('保存目录')
            yield Input(value=self.config.save_path, id='input-path')
            yield Label('开机自启（后台无界面运行）')
            yield Switch(value=startup_linux.is_startup_enabled(), id='switch-autostart')
            with Vertical(id='settings-actions'):
                yield Button('保存', variant='primary', id='btn-save')
                yield Button('取消', id='btn-cancel')

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == 'btn-cancel':
            self.dismiss(False)
            return
        if event.button.id != 'btn-save':
            return

        try:
            key = self.query_one('#input-key', Input).value.strip()
            port = int(self.query_one('#input-port', Input).value.strip() or 0)
            save_path = self.query_one('#input-path', Input).value.strip()
            autostart = self.query_one('#switch-autostart', Switch).value

            if key == '':
                raise ValueError('密钥不能为空')
            if not (1 <= port <= 65535):
                raise ValueError('端口范围 1-65535')

            resolved = paths.ensure_dir(save_path)
            self.config.save_settings(
                key=key,
                port=port,
                save_path=resolved,
                auto_start=autostart,
            )
            ok, msg = startup_linux.set_startup_enabled(autostart)
            if not ok:
                self.query_one('#settings-title', Label).update(f'自启设置失败：{msg}')
                return
            self.dismiss(True)
        except Exception as exc:
            self.query_one('#settings-title', Label).update(f'设置保存失败：{exc}')


class AirDropTUI(App):
    CSS = """
    Screen { background: $surface; }
    #status { padding: 1 2; height: auto; border: round $primary-darken-2; }
    #transfers { padding: 0 2; height: auto; }
    #events { padding: 0 1; height: 1fr; border-top: solid $primary-darken-2; }
    #settings-box { width: 68; height: auto; padding: 1 2; background: $panel;
                    border: round $primary; }
    #settings-title { text-style: bold; height: auto; padding-bottom: 1; }
    #settings-actions { height: auto; padding-top: 1; }
    #settings-actions Button { margin-right: 2; }
    """

    BINDINGS = [
        Binding('q', 'quit_app', '退出'),
        Binding('r', 'refresh_mdns', '刷新广播'),
        Binding('o', 'open_dir', '打开目录'),
        Binding('c', 'copy_url', '复制地址'),
        Binding('s', 'settings', '设置'),
        Binding('i', 'switch_ip', '换网卡'),
        Binding('n', 'toggle_notify', '通知开关'),
    ]

    def __init__(self, config, notifier: LinuxNotifier, runtime: Runtime, bus: EventBus,
                 pin: bool = False):
        super().__init__()
        self.config = config
        self.notifier = notifier
        self.runtime = runtime
        self.bus = bus
        self.pin = pin
        self._transfers: dict[tuple[str, str], dict] = {}
        self._last_status = ''
        self._notify_enabled = notifier.mode != 'off'

    # ---------- 布局 ----------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static('', id='status')
        yield Static('', id='transfers')
        yield RichLog(id='events', wrap=True, max_lines=2000, markup=True)
        yield Footer()

    def on_mount(self) -> None:
        self.title = 'AirDrop Plus'
        self.sub_title = 'iPhone ↔ PC 传输（Linux TUI）'
        log = self.query_one('#events', RichLog)
        for event in self.bus.recent(30):
            log.write(self._format_event(event))
        self.runtime.start()
        if self.pin:
            self.notifier.pin_status(
                'AirDrop Plus 运行中',
                f"{self.runtime.status()['url']}\n{self.config.save_path}",
                folder=self.config.save_path,
            )
        self.set_interval(REFRESH_S, self._tick)

    # ---------- 事件 / 渲染 ----------

    @staticmethod
    def _format_event(event) -> str:
        color = {
            'ok': 'green',
            'warn': 'yellow',
            'error': 'red',
        }.get(event.level, 'cyan')
        detail = f'  [grey62]{event.detail}[/]' if event.detail else ''
        return f'[grey50]{event.clock()}[/] [{color}]●[/] {event.title}{detail}'

    def _tick(self) -> None:
        events = self.bus.drain()
        if events:
            log = self.query_one('#events', RichLog)
            for event in events:
                if event.kind == 'progress':
                    self._update_transfer(event)
                    continue
                log.write(self._format_event(event))

        self._render_status()
        self._render_transfers()
        self._prune_transfers()

    def _update_transfer(self, event) -> None:
        name = event.title
        direction = str(event.meta.get('direction') or 'up')
        written = int(event.meta.get('written') or 0)
        total = int(event.meta.get('total') or 0)
        phase = str(event.meta.get('phase') or 'update')

        key = (direction, name)
        now = time.monotonic()
        prev = self._transfers.get(key)
        speed = prev['speed'] if prev is not None else 0.0
        # 只有间隔够长、差值可信时才重算速度，避免事件抖动导致速度暴涨
        if prev is not None and written > prev['written']:
            dt = now - prev['ts']
            if dt >= 0.15:
                speed = (written - prev['written']) / dt
        if phase == 'done':
            speed = 0.0

        self._transfers[key] = {
            'direction': direction,
            'written': written,
            'total': total,
            'phase': phase,
            'ts': now,
            'speed': speed if phase != 'done' else 0.0,
            'done_at': now if phase == 'done' else None,
        }

    def _prune_transfers(self) -> None:
        now = time.monotonic()
        for key in list(self._transfers):
            done_at = self._transfers[key].get('done_at')
            if done_at is not None and (now - done_at) > TRANSFER_TTL_S:
                self._transfers.pop(key, None)

    def _render_status(self) -> None:
        status = self.runtime.status()
        clips = ClipboardUtil.capabilities()

        if status['mdns_ok']:
            mdns = '[green]● 已广播[/]'
        elif status.get('mdns_retry'):
            mdns = f'[yellow]● 重试中({status["mdns_retry"]})[/]'
        else:
            mdns = '[yellow]● 未广播[/]'

        serv = '[green]● 运行中[/]' if status['alive'] else '[red]● 未就绪[/]'

        text = Text()
        text.append('设备码  ', style='grey62')
        text.append(f'{status["device_id"]}', style='bold cyan')
        text.append('    服务  ', style='grey62')
        text.append_text(Text.from_markup(serv))
        text.append('    mDNS  ', style='grey62')
        text.append_text(Text.from_markup(mdns))

        text.append('\n访问    ', style='grey62')
        text.append(f'{status["url"]}', style='bold')
        text.append('   ← iPhone 快捷指令填这个', style='grey50')
        text.append('\n域名    ', style='grey62')
        text.append(f'{status["mdns_url"]}', style='bold')

        text.append('\n保存    ', style='grey62')
        text.append(f'{status["save_path"]}')

        text.append('\n已接收  ', style='grey62')
        text.append(f'{status["received_files"]} 个文件 / {_human_size(status["received_bytes"])}')

        clip_ok = bool(clips.get('backend') and clips.get('text'))
        clip_backend = clips.get('backend')
        clip_label = ('不可用' if not clip_ok
                      else ('Wayland' if clip_backend == 'wayland' else 'X11'))
        clip_style = 'green' if clip_ok else 'red'
        text.append('    通知  ', style='grey62')
        text.append(self.notifier.describe(), style='green' if self._notify_enabled else 'grey50')
        text.append('    剪贴板  ', style='grey62')
        text.append(clip_label, style=clip_style)
        text.append('    自启  ', style='grey62')
        startup_on = startup_linux.is_startup_enabled()
        text.append('开' if startup_on else '关',
                    style='green' if startup_on else 'grey50')
        text.append(f'({startup_linux.backend()})', style='grey50')

        notes: list[str] = []
        if not clip_ok:
            notes.append(clips.get('reason', '剪贴板不可用'))
        if status['mdns_error']:
            notes.append(f'mDNS：{status["mdns_error"]}')
        for note in notes:
            text.append('\n注意    ', style='grey62')
            text.append(note, style='yellow')

        if status['mdns_ok'] and status['candidates']:
            others = [ip for ip in status['candidates'] if ip != status['ip']]
            if others:
                text.append('\n备用IP  ', style='grey62')
                text.append('  '.join(others[:3]), style='grey50')

        # 只在内容真的变了才 push 给 widget，避免每 250ms 触发一次重绘
        if str(text) != self._last_status:
            self._last_status = str(text)
            self.query_one('#status', Static).update(text)

    def _render_transfers(self) -> None:
        if not self._transfers:
            self.query_one('#transfers', Static).update('')
            return

        text = Text()
        for (direction, name), info in list(self._transfers.items())[-4:]:
            written = info['written']
            total = info['total']
            frac = min(1.0, written / total) if total > 0 else 0.0
            filled = int(frac * BAR_WIDTH)
            label = name if len(name) <= 30 else name[:27] + '…'
            arrow, color = ('↓', 'cyan') if direction == 'down' else ('↑', 'green')

            text.append(f'{arrow} ', style=f'bold {color}')
            text.append(f'{label}  ', style='bold')
            text.append('█' * filled, style=color)
            text.append('░' * (BAR_WIDTH - filled), style='grey30')
            text.append(f'  {frac * 100:5.1f}%', style='cyan')
            text.append(f'  {_human_size(written)}', style='grey62')
            if total > 0:
                text.append(f' / {_human_size(total)}', style='grey50')
            if 0 < info['speed'] < 5 * 1024 ** 3:
                text.append(f'  {_human_size(int(info["speed"]))}/s', style='grey50')
            text.append('\n')

        self.query_one('#transfers', Static).update(text)

    # ---------- 动作 ----------

    def action_quit_app(self) -> None:
        self.runtime.stop()
        try:
            self.notifier.unpin_status()
        except Exception:
            pass
        self.exit()

    def action_refresh_mdns(self) -> None:
        self.runtime.refresh_mdns()
        ClipboardUtil.capabilities(refresh=True)
        self._tick()

    def action_open_dir(self) -> None:
        ok = paths.open_path(self.config.save_path)
        self.bus.publish(
            'ui', '打开保存目录' if ok else '打开目录失败',
            self.config.save_path, level='info' if ok else 'warn',
        )

    def action_copy_url(self) -> None:
        status = self.runtime.status()
        ok, err = ClipboardUtil.set_text(status['url'])
        self.bus.publish(
            'ui', '已复制访问地址' if ok else '复制失败',
            status['url'] if ok else str(err), level='ok' if ok else 'warn',
        )

    def action_switch_ip(self) -> None:
        ip = self.runtime.switch_ip()
        self.bus.publish('ui', '已切换广播 IP', ip, level='warn')

    def action_toggle_notify(self) -> None:
        self._notify_enabled = not self._notify_enabled
        self.notifier.enabled = self._notify_enabled
        self.bus.publish(
            'ui', '桌面通知已' + ('开启' if self._notify_enabled else '关闭'), '',
            level='info',
        )

    def action_settings(self) -> None:
        def done(saved: bool | None) -> None:
            if saved:
                self.bus.publish('ui', '设置已保存', '端口/密钥修改需重启生效', level='ok')
                self._tick()
            self.runtime.config = self.config

        self.push_screen(SettingsScreen(self.config), done)
