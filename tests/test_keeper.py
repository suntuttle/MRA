from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from morning.core import RoutineError, atomic_json
from morning.keeper import main
from morning.state import RunState


class KeeperTests(unittest.TestCase):
    def test_empty_coupang_download_can_retry_but_partial_is_preserved(self):
        from datetime import date
        from morning.browser import retryable_download
        from morning.core import Source
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = Source("sales", date(2026, 12, 1), "MITCHU")
            folder = root / source.folder / "2026-12-01"
            folder.mkdir(parents=True)
            self.assertTrue(retryable_download(root, source, RoutineError("DOWNLOAD_UNCERTAIN")))
            (folder / "unfinished.partial").write_text("partial")
            self.assertFalse(retryable_download(root, source, RoutineError("DOWNLOAD_UNCERTAIN")))

    def run_keeper(self, fail=False, fail_status=False):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"MORNING_ROUTINE_HOME": folder}):
            root = Path(folder)
            (root / "config.yaml").write_text("browser: {}", encoding="utf-8")
            opened, maximum = [], []
            @contextmanager
            def browser(*args, **kwargs):
                context = MagicMock()
                context.pages = [MagicMock()]
                opened.append(context)
                maximum.append(len(opened))
                try:
                    yield context
                finally:
                    opened.remove(context)
            reports = []
            def report(path, data):
                reports.append(data.copy())
                if fail_status and data["state"] == "STARTING":
                    raise PermissionError(13, "simulated status file lock")
                atomic_json(path, data)
                if data["state"] == "IDLE":
                    self.assertEqual(opened, [])
                    with RunState(root):
                        pass
                    (root / "keeper.stop").touch()
            def authenticated(page, site, settings, root):
                if fail and site == "bomnal":
                    raise RoutineError("AUTO_LOGIN_REQUIRES_ATTENTION")
                return page
            with patch("playwright.sync_api.sync_playwright"), patch(
                    "morning.browser.site_context", side_effect=browser), patch(
                    "morning.auto_login.ensure_authenticated", side_effect=authenticated), patch(
                    "morning.browser.session_state"), patch("morning.keeper.atomic_json", side_effect=report):
                self.assertEqual(main(), 0)
            self.assertEqual(max(maximum), 1)
            self.assertEqual(reports[-1]["state"], "STOPPED")
            return json.loads((root / "keeper-status.json").read_text(encoding="utf-8"))

    def test_initial_status_file_denial_does_not_stop_account_checks(self):
        result = self.run_keeper(fail_status=True)
        self.assertTrue(all(v["status"] == "READY" for v in result["accounts"].values()))

    def test_browsers_close_and_lock_is_free_before_idle(self):
        result = self.run_keeper()
        self.assertTrue(all(v["status"] == "READY" for v in result["accounts"].values()))

    def test_failed_account_closes_and_other_accounts_continue(self):
        result = self.run_keeper(True)
        self.assertEqual(result["accounts"]["bomnal"]["status"], "ATTENTION")
        self.assertEqual(result["accounts"]["mitchu"]["status"], "READY")


if __name__ == "__main__":
    unittest.main()
