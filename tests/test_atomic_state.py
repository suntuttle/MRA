import ctypes
from ctypes import wintypes
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from morning.core import atomic_json
from morning.keeper import KeeperReporter


class AtomicStateTests(unittest.TestCase):
    def test_real_windows_reader_lock_is_retried_after_release(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'keeper-status.json'
            atomic_json(target, {'state': 'OLD'})
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            kernel.CreateFileW.restype = wintypes.HANDLE
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.CreateFileW(str(target), 0x80000000, 3, None, 3, 0x80, None)
            self.assertNotEqual(handle, ctypes.c_void_p(-1).value)
            locked = [True]
            def release(delay):
                self.assertEqual(json.loads(target.read_text())['state'], 'OLD')
                kernel.CloseHandle(handle)
                locked[0] = False
            try:
                with patch('morning.core.time.sleep', side_effect=release) as sleep:
                    atomic_json(target, {'state': 'NEW'})
                    self.assertEqual(sleep.call_count, 1)
            finally:
                if locked[0]:
                    kernel.CloseHandle(handle)
            self.assertEqual(json.loads(target.read_text())['state'], 'NEW')
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_persistent_lock_preserves_previous_json_and_cleans_own_temp(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'state.json'
            atomic_json(target, {'state': 'OLD'})
            with patch('pathlib.Path.replace', side_effect=PermissionError(13, 'denied')), patch('morning.core.time.sleep') as sleep:
                with self.assertRaises(PermissionError):
                    atomic_json(target, {'state': 'NEW'})
                self.assertEqual(sleep.call_count, 5)
            self.assertEqual(json.loads(target.read_text())['state'], 'OLD')
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_concurrent_writers_do_not_share_temporary_files(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'state.json'
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda i: atomic_json(target, {'writer': i, 'payload': str(i)*100}), range(40)))
            value = json.loads(target.read_text())
            self.assertEqual(value['payload'], str(value['writer'])*100)
            self.assertEqual(list(Path(directory).glob('*.tmp')), [])

    def test_keeper_survives_and_reports_recovery_without_warning_flood(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            reporter = KeeperReporter(root, {'playauto': {'status': 'READY'}})
            output = io.StringIO()
            with redirect_stdout(output), patch('morning.keeper.atomic_json', side_effect=PermissionError(13, 'denied')):
                self.assertFalse(reporter('STARTING'))
                self.assertFalse(reporter('IDLE'))
            self.assertEqual(output.getvalue().count('작업 실패'), 1)
            with redirect_stdout(output):
                self.assertTrue(reporter('IDLE'))
            self.assertIn('저장 복구', output.getvalue())
            self.assertEqual(json.loads((root/'keeper-status.json').read_text(encoding='utf-8'))['state'], 'IDLE')


if __name__ == '__main__':
    unittest.main()
