"""进程内事件总线。

服务端（Flask 线程）产事件，TUI 定时批量取走——
不直接跨线程操作 UI，避免锁竞争和界面抖动。
"""
import threading
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Event:
    kind: str
    title: str
    detail: str = ''
    level: str = 'info'  # info | ok | warn | error
    meta: dict = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def clock(self) -> str:
        return time.strftime('%H:%M:%S', time.localtime(self.ts))


class EventBus:
    def __init__(self, capacity: int = 500):
        self._events: deque[Event] = deque(maxlen=capacity)
        self._lock = threading.Lock()
        self._subscribers: list = []

    def subscribe(self, callback) -> None:
        with self._lock:
            self._subscribers.append(callback)

    def publish(self, kind: str, title: str, detail: str = '', level: str = 'info', **meta) -> None:
        event = Event(kind=kind, title=title, detail=detail, level=level, meta=meta)
        with self._lock:
            self._events.append(event)
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(event)
            except Exception:
                # 单个订阅者出错不能影响传输主链路
                pass

    def drain(self) -> list[Event]:
        with self._lock:
            events = list(self._events)
            self._events.clear()
        return events

    def recent(self, limit: int = 50) -> list[Event]:
        with self._lock:
            return list(self._events)[-limit:]
