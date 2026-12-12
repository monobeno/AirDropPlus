"""在 server.py 之上叠加双向传输进度，不改上游任何一行。

上传（手机→电脑）：覆盖 `_write_upload_stream`。
下载（电脑→手机）：替换 `/file/receive` 的视图函数，把响应体换成计数生成器。

两个方向都按 100ms 节流，事件经 EventBus 交给 UI，请求线程里不做任何 UI 操作。
"""
import os
import time

from flask import request

from server import Server as _BaseServer


def _iter_with_progress(inner, emit, name: str, total: int, interval: float):
    """包住文件响应体：边发边报进度；客户端中断时 finally 仍会跑。"""
    written = 0
    last = 0.0
    emit(name, 0, total, 'start')
    try:
        for chunk in inner:
            written += len(chunk)
            now = time.monotonic()
            if now - last >= interval:
                last = now
                emit(name, written, total, 'update')
            yield chunk
    finally:
        emit(name, written, max(total, written), 'done')
        closer = getattr(inner, 'close', None)
        if closer is not None:
            try:
                closer()
            except Exception:
                pass


class Server(_BaseServer):
    def __init__(self, config, notifier, bus=None, progress_interval: float = 0.1):
        super().__init__(config, notifier)
        self.bus = bus
        self._progress_interval = progress_interval
        self._patch_download_progress()

    # ---------- 事件 ----------

    def _emit(self, name: str, written: int, total: int, phase: str, direction: str):
        if self.bus is None:
            return
        self.bus.publish(
            'progress',
            name,
            phase=phase,
            written=written,
            total=total,
            direction=direction,
        )

    # ---------- 手机 -> 电脑 ----------

    def _write_upload_stream(self, file_stream, file_path: str, head_bytes: bytes):
        total = 0
        try:
            total = int(request.content_length or 0)
        except Exception:
            total = 0

        name = os.path.basename(file_path)
        written = 0
        last_emit = 0.0
        chunk_size = self.STREAM_CHUNK_BYTES

        self._emit(name, 0, total, 'start', 'up')

        with open(file_path, 'wb') as handle:
            if head_bytes:
                handle.write(head_bytes)
                written += len(head_bytes)

            while True:
                chunk = file_stream.read(chunk_size)
                if not chunk:
                    break
                handle.write(chunk)
                written += len(chunk)

                now = time.monotonic()
                if now - last_emit >= self._progress_interval:
                    last_emit = now
                    self._emit(name, written, total, 'update', 'up')

        self._emit(name, written, max(total, written), 'done', 'up')
        return written

    # ---------- 电脑 -> 手机 ----------

    def _patch_download_progress(self):
        """把 receive_file 的视图函数换成带进度的版本。

        替换 view_functions 而不是重新注册路由：不用复制上游逻辑，
        也不会撞上重复 endpoint。
        """
        endpoint = 'server.receive_file'
        original = self.app.view_functions.get(endpoint)
        if original is None:
            return

        def wrapped(*args, **kwargs):
            response = self.app.make_response(original(*args, **kwargs))
            return self._attach_progress(response)

        wrapped.__name__ = 'receive_file_with_progress'
        self.app.view_functions[endpoint] = wrapped

    def _attach_progress(self, response):
        path = (request.form.get('path') or '').strip()
        name = os.path.basename(path) or 'download'
        total = int(getattr(response, 'content_length', 0) or 0)
        inner = getattr(response, 'response', None)

        if inner is None or isinstance(inner, (bytes, str, list)):
            # 错误响应 / 内存中的小响应，没必要包一层
            return response

        response.response = _iter_with_progress(
            inner,
            lambda n, w, t, p: self._emit(n, w, t, p, 'down'),
            name,
            total,
            self._progress_interval,
        )
        # 交给 WSGI 迭代，才能拿到分片
        response.direct_passthrough = False
        return response
