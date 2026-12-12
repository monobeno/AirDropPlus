"""Linux 移植层的离线自测（不依赖网络、不弹窗、不写用户目录）。

    python -m unittest tests.test_linux_platform -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Config  # noqa: E402
from linux.events import EventBus  # noqa: E402
from linux.single_instance import AlreadyRunning, SingleInstance  # noqa: E402
import utils  # noqa: E402

MINIMAL_INI = """[config]
key = testkey
save_path =
port = 53999
basic_notifier = 0
startup_notify = 0
show_icon = 0
device_id =
auto_start = 0
language = zh
[info]
version = 1.7
"""


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'config.ini')
        with open(self.path, 'w', encoding='utf-8') as handle:
            handle.write(MINIMAL_INI)

    def tearDown(self):
        self.tmp.cleanup()

    def test_device_id_generated_and_persisted(self):
        config = Config(self.path)
        self.assertRegex(config.device_id, r'^[a-z0-9]{6}$')
        self.assertTrue(config.is_first_run)
        # 重新加载应复用同一个设备码
        self.assertEqual(Config(self.path).device_id, config.device_id)

    def test_save_path_falls_back_to_existing_dir(self):
        config = Config(self.path)
        self.assertTrue(os.path.isdir(config.save_path))

    def test_atomic_write_keeps_comments(self):
        config = Config(self.path)
        config.set_port(54123)
        text = Path(self.path).read_text(encoding='utf-8')
        self.assertIn('port = 54123', text)
        self.assertEqual(Config(self.path).port, 54123)

    def test_port_validation(self):
        config = Config(self.path)
        with self.assertRaises(ValueError):
            config.set_port(70000)


class SingleInstanceTest(unittest.TestCase):
    def test_second_acquire_is_rejected(self):
        first = SingleInstance(name='unittest.lock')
        second = SingleInstance(name='unittest.lock')
        first.acquire()
        try:
            self.assertIsNotNone(SingleInstance.probe(name='unittest.lock'))
            with self.assertRaises(AlreadyRunning):
                second.acquire()
        finally:
            first.release()
        self.assertIsNone(SingleInstance.probe(name='unittest.lock'))


class UtilsTest(unittest.TestCase):
    def test_is_image_file_reads_header_only(self):
        with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as handle:
            handle.write(b'\x89PNG\r\n\x1a\n' + b'\x00' * 32)
            png = handle.name
        with tempfile.NamedTemporaryFile(suffix='.bin', delete=False) as handle:
            handle.write(b'not an image at all')
            other = handle.name
        try:
            self.assertTrue(utils.is_image_file(png))
            self.assertFalse(utils.is_image_file(other))
            self.assertFalse(utils.is_image_file('/nonexistent/file.png'))
        finally:
            os.unlink(png)
            os.unlink(other)

    def test_local_ipv4_is_valid(self):
        ip = utils.get_local_ipv4()
        self.assertRegex(ip, r'^\d+\.\d+\.\d+\.\d+$')


class EventBusTest(unittest.TestCase):
    def test_drain_and_capacity(self):
        bus = EventBus(capacity=3)
        received = []
        bus.subscribe(received.append)
        for i in range(5):
            bus.publish('test', f'event-{i}')
        self.assertEqual(len(received), 5)      # 订阅者收到全部
        self.assertEqual(len(bus.drain()), 3)   # 缓冲只留最近 3 条
        self.assertEqual(bus.drain(), [])


class ClipboardCapabilityTest(unittest.TestCase):
    def test_capabilities_shape(self):
        from clipboard import ClipboardUtil

        caps = ClipboardUtil.capabilities()
        self.assertIn('backend', caps)
        if caps['backend'] is None:
            self.assertIn('apt install', caps['reason'])


if __name__ == '__main__':
    unittest.main()
