"""服务运行时：HTTP 服务、mDNS 广播、网络变化恢复监控。

对应上游 AirDropPlus.py 里的同名逻辑，但去掉托盘/图标，改为事件化，
这样 TUI 与 headless 两种模式能共用同一套骨架。
"""
import signal
import threading
import time
import urllib.request

import utils
from mdns import MdnsAdvertiser

from . import paths
from .server_linux import Server

_HEALTH_INTERVAL_S = 8.0
_MDNS_REFRESH_S = 60.0
_HEALTH_FAILS_BEFORE_RESTART = 3


def _describe_mdns_error(exc: Exception, device_id: str) -> str:
    """zeroconf 的 NonUniqueNameException 的 str 是空串，直接展示会是无字天书。"""
    raw = str(exc).strip()
    if raw:
        return raw
    if type(exc).__name__ == 'NonUniqueNameException':
        return (
            f'{device_id}.local 名称被占用（可能是上次异常退出的残留记录或另一个实例），'
            '稍后会自动重试，一般 1~2 分钟内恢复'
        )
    return type(exc).__name__


class Runtime:
    def __init__(self, config, notifier, bus, ip: str | None = None,
                 host: str = '0.0.0.0'):
        self.config = config
        self.notifier = notifier
        self.bus = bus
        self.host = host
        self._forced_ip = ip

        self.local_ip = ip or utils.get_local_ipv4()
        self.mdns_ok = False
        self.mdns_error: str | None = None
        self.started_at = time.time()
        self.received_files = 0
        self.received_bytes = 0

        self._server: Server | None = None
        self._server_thread: threading.Thread | None = None
        self._monitor_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._mdns_lock = threading.Lock()
        self._mdns: MdnsAdvertiser | None = None
        self._mdns_retry_at = 0.0
        self._mdns_retry_count = 0

        self.bus.subscribe(self._on_event)

    # ---------- 事件统计 ----------

    def _on_event(self, event):
        if event.kind == 'received_file':
            self.received_files += 1
            self.received_bytes += int(event.meta.get('size') or 0)
        elif event.kind == 'received_files':
            self.received_files += int(event.meta.get('count') or 0)

    # ---------- 生命周期 ----------

    def start(self):
        self._start_http_server()
        # zeroconf 会绑定当前线程的事件循环并做「循环是否被阻塞」的看门狗检测，
        # 因此注册必须放在独立线程里跑：否则在 TUI（asyncio）线程里调用
        # 会直接抛 EventLoopBlocked，广播永远失败。
        threading.Thread(
            target=lambda: self.refresh_mdns(self.local_ip),
            name='AirDropPlus-mDNS', daemon=True,
        ).start()
        self._monitor_thread = threading.Thread(
            target=self._monitor, name='AirDropPlus-Recovery', daemon=True
        )
        self._monitor_thread.start()
        self.bus.publish(
            'service_start',
            '服务已启动',
            f'http://{self.local_ip}:{self.config.port}',
            level='ok',
            ip=self.local_ip,
            port=self.config.port,
        )

    def stop(self):
        self._stop.set()
        with self._mdns_lock:
            if self._mdns is not None:
                try:
                    self._mdns.stop()
                except Exception:
                    pass
                self._mdns = None

    # ---------- HTTP ----------

    def _run_http_server(self):
        try:
            self._server = Server(self.config, self.notifier, bus=self.bus)
            self._server.run(host=self.host, port=self.config.port)
        except Exception as exc:
            self.bus.publish('error', 'HTTP 服务启动失败', str(exc), level='error')
            self.notifier.notify('启动失败', str(exc))

    def _start_http_server(self):
        if self._server_thread is not None and self._server_thread.is_alive():
            return
        self._server_thread = threading.Thread(
            target=self._run_http_server, name='AirDropPlus-HTTP', daemon=True
        )
        self._server_thread.start()

    def _is_healthy(self, timeout: float = 2.0) -> bool:
        url = f'http://127.0.0.1:{self.config.port}/device/info'
        try:
            req = urllib.request.Request(url, headers={'Connection': 'close'})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(getattr(resp, 'status', 200)) == 200
        except Exception:
            return False

    # ---------- mDNS ----------

    def refresh_mdns(self, ip: str | None = None) -> tuple[str, str | None]:
        if ip is None:
            ip = self._forced_ip or utils.get_local_ipv4()

        with self._mdns_lock:
            old = self._mdns
            self._mdns = None
            if old is not None:
                try:
                    old.stop()
                except Exception:
                    pass

            try:
                advertiser = MdnsAdvertiser(self.config.device_id, self.config.port, ip)
                advertiser.start()
                self._mdns = advertiser
                self.local_ip = ip
                self.mdns_ok = True
                self.mdns_error = None
                self._mdns_retry_count = 0
                self._mdns_retry_at = 0.0
                self.bus.publish(
                    'mdns_ok', 'mDNS 已广播',
                    f'{self.config.device_id}.local -> {ip}',
                    level='ok',
                )
            except Exception as exc:
                self.mdns_ok = False
                self.mdns_error = _describe_mdns_error(exc, self.config.device_id)
                # 上次进程异常退出会留下未过期的记录，导致名称冲突；
                # 这类失败通常 1~2 分钟内自愈，所以退避重试而不是直接放弃
                self._mdns_retry_count += 1
                delay = min(60.0, 5.0 * (2 ** min(self._mdns_retry_count - 1, 4)))
                self._mdns_retry_at = time.monotonic() + delay
                self.bus.publish('mdns_fail', 'mDNS 广播失败', self.mdns_error, level='warn')

        return self.local_ip, self.mdns_error

    # ---------- 网络变化监控 ----------

    def _monitor(self):
        last_tick = time.monotonic()
        last_refresh = last_tick
        last_signature = utils.get_network_signature() or (self.local_ip,)
        failed = 0

        while not self._stop.wait(_HEALTH_INTERVAL_S):
            now = time.monotonic()
            woke_from_sleep = (now - last_tick) > (_HEALTH_INTERVAL_S * 3)
            last_tick = now

            current = utils.get_network_signature() or (utils.get_local_ipv4(),)
            changed = current != last_signature
            periodic = (now - last_refresh) >= _MDNS_REFRESH_S

            if woke_from_sleep or changed or periodic:
                if changed:
                    self.bus.publish(
                        'net_change', '网络变化',
                        f'{last_signature[0]} -> {current[0]}',
                        level='warn',
                    )
                self.refresh_mdns(None if self._forced_ip is None else self._forced_ip)
                last_signature = current
                last_refresh = now
            elif not self.mdns_ok and now >= self._mdns_retry_at:
                # 名称冲突重试：成功即恢复，不需要用户干预
                self.refresh_mdns(None if self._forced_ip is None else self._forced_ip)
                last_refresh = now

            if self._is_healthy():
                failed = 0
                continue

            failed += 1
            if failed >= _HEALTH_FAILS_BEFORE_RESTART:
                if self._server_thread is None or not self._server_thread.is_alive():
                    self.bus.publish('service_restart', 'HTTP 服务已重启', '', level='warn')
                    self._start_http_server()
                failed = 0

    # ---------- 查询 ----------

    def candidates(self) -> list[str]:
        return utils.get_local_ipv4_candidates()

    def switch_ip(self) -> str:
        """在候选网卡间轮换（多网卡 / VPN 场景）。"""
        items = self.candidates()
        if not items:
            return self.local_ip
        try:
            idx = items.index(self.local_ip)
        except ValueError:
            idx = 0
        self._forced_ip = items[(idx + 1) % len(items)]
        self.refresh_mdns(self._forced_ip)
        return self._forced_ip

    def status(self) -> dict:
        return {
            'device_id': self.config.device_id,
            'port': self.config.port,
            'ip': self.local_ip,
            'mdns_ok': self.mdns_ok,
            'mdns_error': self.mdns_error,
            'mdns_retry': self._mdns_retry_count,
            'save_path': self.config.save_path,
            'alive': self._server_thread is not None and self._server_thread.is_alive(),
            'uptime': time.time() - self.started_at,
            'received_files': self.received_files,
            'received_bytes': self.received_bytes,
            'candidates': self.candidates(),
            'url': f'http://{self.local_ip}:{self.config.port}',
            'mdns_url': f'http://{self.config.device_id}.local:{self.config.port}',
        }


def graceful_exit(code: int = 0):
    try:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
    except Exception:
        pass
    os_exit(code)


def os_exit(code: int = 0):
    import os
    os._exit(code)
