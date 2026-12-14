from datetime import date
import unittest
from unittest.mock import Mock,patch
from playwright.sync_api import TimeoutError
from morning.browser import wait_wing_sales_screen
from morning.core import RoutineError,Source

class SalesReadinessTests(unittest.TestCase):
    def setup_page(self,failures):
        page=Mock();page.url='https://wing.coupang.com/tenants/business-insight/sales-analysis?start_date=2026-12-11&end_date=2026-12-11'
        heading=Mock();heading.wait_for.side_effect=failures
        denied=Mock();denied.count.return_value=0
        page.get_by_role.side_effect=lambda role,**kw: denied if kw.get('name')=='Access Denied' else heading
        page.locator.return_value.count.return_value=0
        page.reload.return_value.status=200
        return page,heading

    def test_initial_page_timeout_reloads_once_before_any_download(self):
        page,heading=self.setup_page([TimeoutError('late'),None])
        with patch('morning.browser.wait_authenticated') as auth,patch('morning.browser.page_state',return_value={}):
            wait_wing_sales_screen(page,Source('sales',date(2026,12,11),'MITCHU'),{})
        self.assertEqual(heading.wait_for.call_count,2)
        page.reload.assert_called_once()
        auth.assert_called_once_with(page,'mitchu',{})

    def test_permanent_timeout_has_specific_code_and_no_unlimited_retry(self):
        page,heading=self.setup_page([TimeoutError('late'),TimeoutError('late')])
        with patch('morning.browser.wait_authenticated'),patch('morning.browser.page_state',return_value={}):
            with self.assertRaisesRegex(RoutineError,'WING_SALES_SCREEN_NOT_READY'):
                wait_wing_sales_screen(page,Source('sales',date(2026,12,11),'MITCHU'),{})
        page.reload.assert_called_once()

    def test_login_screen_does_not_reload_or_submit(self):
        page,heading=self.setup_page([TimeoutError('late')]);page.locator.return_value.count.return_value=1
        with self.assertRaisesRegex(RoutineError,'AUTH_MANUAL_REQUIRED'):
            wait_wing_sales_screen(page,Source('sales',date(2026,12,11),'MITCHU'),{})
        page.reload.assert_not_called()

    def test_reload_access_denied_stops(self):
        page,heading=self.setup_page([TimeoutError('late')]);page.reload.return_value.status=403
        with patch('morning.browser.page_state',return_value={}):
            with self.assertRaisesRegex(RoutineError,'SITE_ACCESS_DENIED'):
                wait_wing_sales_screen(page,Source('sales',date(2026,12,11),'MITCHU'),{})
        page.reload.assert_called_once()

if __name__=='__main__':unittest.main()
