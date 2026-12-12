"""单实例保护（flock）。

比原版"扫进程名找 AirDropPlus.exe"便宜得多，也更准：
进程一退出内核自动释放锁，不会留下僵尸锁。
"""
import errno
import fcntl
import os

from . import paths

LOCK_NAME = 'service.lock'


class AlreadyRunning(RuntimeError):
    def __init__(self, pid: int | None):
        self.pid = pid
        super().__init__(f'AirDrop Plus 已在运行（pid={pid}）' if pid else 'AirDrop Plus 已在运行')


class SingleInstance:
    def __init__(self, name: str = LOCK_NAME):
        self.path = paths.runtime_dir() / name
        self._fd: int | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise AlreadyRunning(self.read_pid()) from None
            raise

        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._fd = fd

    def read_pid(self) -> int | None:
        try:
            raw = self.path.read_text().strip()
            return int(raw) if raw.isdigit() else None
        except (OSError, ValueError):
            return None

    def release(self) -> None:
        if self._fd is None:
            return
        try:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self._fd)
        except OSError:
            pass
        self._fd = None
        try:
            self.path.unlink()
        except OSError:
            pass

    @classmethod
    def probe(cls, name: str = LOCK_NAME) -> int | None:
        """不占锁，只查有没有活着的实例（给 TUI 提示用）。"""
        path = paths.runtime_dir() / name
        if not path.is_file():
            return None
        try:
            fd = os.open(path, os.O_RDWR)
        except OSError:
            return None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return None
        except OSError:
            try:
                raw = path.read_text().strip()
                return int(raw) if raw.isdigit() else 0
            except OSError:
                return 0
        finally:
            os.close(fd)
