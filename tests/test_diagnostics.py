import io
import json
import logging
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from morning.core import RoutineError, Source
from morning.diagnostics import clean, failure, google_failure
from morning.sheets import GoogleSheetsRepository
from launcher import LoggedStream


class DiagnosticsTests(unittest.TestCase):
    def test_print_arguments_form_one_readable_log_line(self):
        output = io.StringIO()
        logger = logging.Logger('test')
        logger.addHandler(logging.StreamHandler(output))
        with redirect_stdout(LoggedStream(io.StringIO(), logger)):
            print('inventory:MITCHU:2026-12-04', 'BLOCKED', 'DOWNLOAD_UNCERTAIN')
        self.assertEqual(output.getvalue().strip(), 'inventory:MITCHU:2026-12-04 BLOCKED DOWNLOAD_UNCERTAIN')

    def test_http_error_keeps_status_range_and_action_without_token(self):
        error = RuntimeError('not logged: password=secret-example')
        error.resp = Mock(status=403)
        error.content = json.dumps({'error': {'status': 'PERMISSION_DENIED', 'message': 'Denied https://sheets.googleapis.com/test?access_token=hidden-token', 'errors': [{'reason': 'forbidden'}]}}).encode()
        repo = object.__new__(GoogleSheetsRepository)
        repo.id = 'document-example'
        repo.api = Mock()
        repo.api.values.return_value.get.return_value.execute.side_effect = error
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaisesRegex(RoutineError, 'GOOGLE_READ_FAILED'):
            repo.read_range("'12월'!B2:Q20")
        text = output.getvalue()
        for expected in ('HTTP상태=403', 'forbidden', "'12월'!B2:Q20", '다음조치=', 'RuntimeError'):
            self.assertIn(expected, text)
        for secret in ('hidden-token', 'secret-example'):
            self.assertNotIn(secret, text)

    def test_sensitive_browser_exception_never_printed(self):
        output = io.StringIO()
        with redirect_stdout(output):
            try:
                raise ValueError('locator.fill("private-password") token=private-token')
            except ValueError as error:
                failure('AUTO_LOGIN_REQUIRES_ATTENTION', error)
        self.assertIn('ValueError', output.getvalue())
        self.assertIn('발생위치=', output.getvalue())
        self.assertNotIn('private-password', output.getvalue())
        self.assertNotIn('private-token', output.getvalue())
        redacted = clean('password="sample-pass" Bearer sample-token https://host/path?key=sample-key')
        for secret in ('sample-pass', 'sample-token', 'sample-key'):
            self.assertNotIn(secret, redacted)

    def test_download_timeout_has_button_network_and_stage_evidence(self):
        from playwright.sync_api import sync_playwright
        from morning.browser import collect_one
        output = io.StringIO()
        with TemporaryDirectory() as tmp, sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page()
            page.route('https://example.test/**', lambda route: route.fulfill(status=503, body='unavailable', headers={'Access-Control-Allow-Origin': '*'}))
            page.set_content('<button onclick="fetch(\'https://example.test/export?token=must-not-log\')">다운로드</button>')
            source = Source('inventory', date(2026, 12, 4), 'MITCHU')
            status = {}
            with redirect_stdout(output), patch('morning.browser.prepare', return_value=page.get_by_role('button', name='다운로드')):
                with self.assertRaisesRegex(RoutineError, 'DOWNLOAD_UNCERTAIN'):
                    collect_one(page, source, date(2026, 12, 4), {'download_timeout_ms': 1200}, Path(tmp), status, {}, lambda: None)
            browser.close()
        text = output.getvalue()
        for expected in ('다운로드 버튼 클릭 완료', '대기 시간 초과', 'HTTP상태=503', '다운로드 시작 이벤트 대기', '계정=mitchu', '파일목록=', '다음조치='):
            self.assertIn(expected, text)
        self.assertNotIn('must-not-log', text)


if __name__ == '__main__':
    unittest.main()
