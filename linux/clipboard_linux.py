"""Linux 剪贴板实现。

Wayland 走 wl-clipboard（wl-paste / wl-copy），X11 走 xclip。
都是「按需调用」——不轮询剪贴板，空闲时零 CPU 占用。

注意：GNOME 的 Wayland 会话与 XWayland 剪贴板并不总是互通，
所以优先选 wl-clipboard；只有纯 X11 会话才用 xclip。
"""
import base64
import io
import os
import shutil
import subprocess
import tempfile
import time
import urllib.parse

TIMEOUT_S = 2.0
MAX_TEXT_BYTES = 8 * 1024 * 1024

TEXT_TYPES = (
    'text/plain;charset=utf-8',
    'text/plain',
    'UTF8_STRING',
    'STRING',
    'TEXT',
)

_backend_cache: str | None = None
_probe_cache: dict | None = None
_probe_ts = 0.0
_PROBE_TTL_S = 30.0


def _which(name: str) -> str | None:
    return shutil.which(name)


def reset_detect():
    global _backend_cache, _probe_cache, _probe_ts
    _backend_cache = None
    _probe_cache = None
    _probe_ts = 0.0


def detect_backend() -> str:
    """'wayland' | 'x11' | ''（不可用）。"""
    global _backend_cache
    if _backend_cache is not None:
        return _backend_cache

    if os.environ.get('WAYLAND_DISPLAY') and _which('wl-paste') and _which('wl-copy'):
        _backend_cache = 'wayland'
    elif os.environ.get('DISPLAY') and _which('xclip'):
        _backend_cache = 'x11'
    else:
        _backend_cache = ''
    return _backend_cache


def _run(cmd: list[str], stdin_bytes: bytes | None = None) -> tuple[int, bytes, bytes]:
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=TIMEOUT_S,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return 124, b'', b'timeout'
    except FileNotFoundError as exc:
        return 127, b'', str(exc).encode()
    except OSError as exc:
        return 128, b'', str(exc).encode()


def _run_detached(cmd: list[str], stdin_bytes: bytes | None = None) -> tuple[int, bytes]:
    """写剪贴板专用：wl-copy / xclip 写入后会 fork 一个常驻子进程持有选区。

    如果沿用 PIPE 捕获输出，communicate() 会一直等继承的管道 EOF（等到选区失效），
    于是每次写入都白等 2 秒。这里把 stderr 指向临时文件、stdout 直接丢弃，
    父进程写完立刻返回，我们只关心返回码。
    """
    err_file = tempfile.TemporaryFile()
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_bytes,
            stdout=subprocess.DEVNULL,
            stderr=err_file,
            timeout=TIMEOUT_S,
        )
        err_file.seek(0)
        return proc.returncode, err_file.read()
    except subprocess.TimeoutExpired:
        return 124, b'timeout'
    except FileNotFoundError as exc:
        return 127, str(exc).encode()
    except OSError as exc:
        return 128, str(exc).encode()
    finally:
        err_file.close()


def _list_types() -> list[str]:
    backend = detect_backend()
    if backend == 'wayland':
        rc, out, _ = _run(['wl-paste', '--list-types'])
    elif backend == 'x11':
        rc, out, _ = _run(['xclip', '-selection', 'clipboard', '-o', '-t', 'TARGETS'])
    else:
        return []
    if rc != 0 or not out:
        return []
    return [line.strip() for line in out.decode('utf-8', 'replace').splitlines() if line.strip()]


def _read(mime: str) -> tuple[int, bytes, bytes]:
    backend = detect_backend()
    if backend == 'wayland':
        return _run(['wl-paste', '--no-newline', '--type', mime])
    if backend == 'x11':
        return _run(['xclip', '-selection', 'clipboard', '-o', '-t', mime])
    return 1, b'', b'no backend'


def _unavailable_msg() -> str:
    return (
        '剪贴板不可用：未检测到 wl-clipboard 或 xclip。'
        'Wayland 请执行 sudo apt install wl-clipboard；X11 请执行 sudo apt install xclip。'
    )


def _parse_uri_list(text: str) -> list[str]:
    paths: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if line == '' or line.startswith('#'):
            continue
        if not line.lower().startswith('file://'):
            continue
        parsed = urllib.parse.urlparse(line)
        path = urllib.parse.unquote(parsed.path)
        if parsed.netloc and parsed.netloc not in ('localhost', ''):
            continue
        if os.path.isfile(path):
            paths.append(path)
    return paths


class ClipboardUtil:
    @staticmethod
    def get_text() -> tuple[bool, object]:
        if detect_backend() == '':
            return False, _unavailable_msg()

        types = _list_types()

        # 文件管理器复制文件时会同时提供 text/uri-list 和 text/plain。
        # 若先按文本返回，手机端只会收到一串路径；这里主动让位给文件通道，
        # server.py 的 text -> file -> img 回退顺序不用改。
        if 'text/uri-list' in types:
            rc, out, _ = _read('text/uri-list')
            if rc == 0 and _parse_uri_list(out.decode('utf-8', 'replace')):
                return False, None

        for mime in TEXT_TYPES:
            if mime not in types:
                continue
            rc, out, err = _read(mime)
            if rc != 0:
                continue
            if len(out) > MAX_TEXT_BYTES:
                out = out[:MAX_TEXT_BYTES]
            return True, out.decode('utf-8', 'replace').rstrip('\x00')

        # 有些应用只声明普通文本目标，兜底再试一次默认读取
        rc, out, err = _read('text/plain;charset=utf-8')
        if rc == 0 and out:
            return True, out.decode('utf-8', 'replace').rstrip('\x00')
        return False, None

    @staticmethod
    def get_files() -> tuple[bool, object]:
        if detect_backend() == '':
            return False, _unavailable_msg()

        types = _list_types()
        if 'text/uri-list' not in types:
            return False, None

        rc, out, err = _read('text/uri-list')
        if rc != 0:
            return False, err.decode('utf-8', 'replace') or None
        paths = _parse_uri_list(out.decode('utf-8', 'replace'))
        if not paths:
            return False, None
        return True, paths

    @staticmethod
    def set_text(text: str) -> tuple[bool, object]:
        backend = detect_backend()
        if backend == '':
            return False, _unavailable_msg()

        payload = str(text).encode('utf-8')
        if backend == 'wayland':
            cmd = ['wl-copy', '--type', 'text/plain;charset=utf-8']
        else:
            cmd = ['xclip', '-selection', 'clipboard', '-i']

        rc, err = _run_detached(cmd, payload)
        if rc != 0:
            detail = err.decode('utf-8', 'replace').strip()
            return False, detail or f'写剪贴板失败 (rc={rc})'
        return True, None

    @staticmethod
    def get_img_base64() -> tuple[bool, str]:
        if detect_backend() == '':
            return False, _unavailable_msg()

        types = _list_types()
        candidates = [mime for mime in types if mime.startswith('image/')]
        if not candidates:
            return False, '未复制图像'

        for mime in candidates:
            rc, out, err = _read(mime)
            if rc != 0 or not out:
                continue

            if mime != 'image/png':
                try:
                    from PIL import Image

                    with Image.open(io.BytesIO(out)) as img:
                        buf = io.BytesIO()
                        img.convert('RGB').save(buf, format='PNG')
                        out = buf.getvalue()
                except Exception:
                    continue

            return True, base64.b64encode(out).decode('utf-8')

        return False, '未复制图像'

    @staticmethod
    def capabilities(refresh: bool = False) -> dict:
        """后端探测结果带 30s 缓存：TUI 每 250ms 调一次也不会产生系统调用。

        只探测「装了没有」不够——systemd 用户服务里 wl-paste 能装但会卡死
        （没有图形会话的 seat），所以这里做一次有超时的活性探测。
        """
        global _probe_cache, _probe_ts

        now = time.monotonic()
        if _probe_cache is not None and not refresh and (now - _probe_ts) < _PROBE_TTL_S:
            return _probe_cache

        backend = detect_backend()
        if backend == '':
            _probe_cache = {
                'backend': None,
                'text': False,
                'files': False,
                'image': False,
                'reason': _unavailable_msg(),
            }
            _probe_ts = now
            return _probe_cache

        # 活性探测：拿不到剪贴板类型列表就当不可用
        rc, out, err = _run(
            ['wl-paste', '--list-types'] if backend == 'wayland'
            else ['xclip', '-selection', 'clipboard', '-o', '-t', 'TARGETS']
        )
        if rc == 124:
            reason = (
                '剪贴板无响应：当前进程连不上图形会话（常见于 systemd 服务 / SSH / tmux 远端）。'
                '文件传输不受影响。'
            )
            _probe_cache = {
                'backend': backend, 'text': False, 'files': False,
                'image': False, 'reason': reason,
            }
            _probe_ts = now
            return _probe_cache

        _probe_cache = {
            'backend': backend,
            'text': True,
            'files': True,
            'image': True,
            'reason': '',
        }
        _probe_ts = now
        return _probe_cache
