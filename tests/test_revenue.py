from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook
from openpyxl.utils.cell import range_boundaries

from morning.core import RoutineError, Source, atomic_json, serial
from morning.revenue import RevenueRunner, find_collected, rocket_totals
from morning.state import RunState
from test_core import MemorySheets


HEADERS = ["결제완료일", "쇼핑몰", "쇼핑몰상품코드", "쇼핑몰주문번호",
           "쇼핑몰원주문번호", "수령자명", "쿠팡금액", "네이버금액", "주문수량",
           "온라인상품명", "옵션", "SKU상품명", "세트상품명", "운송장번호", "총출고수량", "배송처"]


class RevenueSheets(MemorySheets):
    def __init__(self, target):
        super().__init__()
        self.cells = {}
        self.order_sheet = f"플토 {target:%Y%m}"
        self.daily_sheet = f"★일매출★{target:%y}년{target.month}월"
        self.grids = {name: {"properties": {"gridProperties": {"rowCount": 500, "columnCount": 40}}}
                      for name in (self.order_sheet, self.daily_sheet)}
        for col, value in enumerate(HEADERS, 2):
            self.cells[self.order_sheet, 1, col] = value
        self.cells[self.order_sheet, 1, 1] = "=1"
        self.cells[self.daily_sheet, 43, 1] = serial(target)
        self.cells[self.daily_sheet, 43, 16] = '=SUMIF(C:C,"도착보장",I:I)'
        self.cells[self.daily_sheet, 43, 13] = 123

    def grid(self, name):
        if name not in self.grids:
            raise RoutineError("TARGET_SHEET_MISSING")
        return self.grids[name]["properties"]

    def read_range(self, a1, formulas=False):
        sheet, area = a1.rsplit("!", 1)
        sheet = sheet.strip("'").replace("''", "'")
        left, top, right, bottom = range_boundaries(area)
        return self.snapshot(type("Range", (), {
            "sheet": sheet, "row": top, "col": left,
            "height": bottom - top + 1, "width": right - left + 1})(), formulas)


class RevenueTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.day = date(2026, 11, 30)
        self.folder = self.root / "data" / "runs" / "2026-12-01"
        self.folder.mkdir(parents=True)
        self.files, self.status, self.empty = {}, {}, []
        self.orders = self.row("스마트스토어", "000123456789012345")
        self.delivery = self.row("스마트스토어", "000123456789012346")
        self.add(Source("orders", self.day), [HEADERS, self.orders])
        self.add(Source("fulfillment", self.day), [HEADERS, self.delivery])
        for account, amount, count in (("BOMNAL", 2210590, 73), ("MITCHU", 59700, 3)):
            self.add(Source("sales", self.day, account), [
                ["옵션 ID", "판매방식", "매출(원)", "판매량"],
                ["0001", "로켓그로스", amount, count],
                ["0002", "판매자배송", 999999, 500],
                ["合計", "CGF", 100, 1],
                ["合計2", "로켓배송", 100, 1],
                ["합계", "전체", amount + 100, count + 10],
            ])
        self.save_indexes()
        self.repo = RevenueSheets(self.day)
        self.report = {}
        self.state = RunState(self.root / "state")
        self.addCleanup(lambda: self.state.__exit__(None, None, None))

    def row(self, channel, order_id):
        return [self.day, channel, "00001111", order_id, order_id, "테스트",
                0, 10000, 1, "스마트스토어 상품명 유지", "옵션", "SKU", "", "", 1, "사무실"]

    def add(self, source, rows):
        filename = "매출관리_test.xlsx" if not source.account else "SELLER_INSIGHTS_VENDOR_ITEM_METRICS_test.xlsx"
        path = self.folder / source.folder / source.query_date.isoformat() / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        workbook = Workbook()
        workbook.active.title = "vendor item metrics" if source.account else "Sheet"
        for row in rows:
            workbook.active.append(row)
        workbook.save(path)
        workbook.close()
        self.files[source.key] = path.relative_to(self.folder).as_posix()
        self.status[source.key] = "VALIDATED"
        return path

    def save_indexes(self):
        atomic_json(self.folder / "inputs.json", {"files": self.files, "empty_sources": self.empty})
        atomic_json(self.folder / "collection.json", {"files": self.files, "status": self.status, "errors": {}})

    def run_job(self, dry=False):
        def record(key, status, **details):
            self.report[key] = {"status": status, **details}
        runner = RevenueRunner(self.repo, self.state, self.folder, self.day, dry, record)
        return runner.run({}, self.root, self.folder)

    def legacy_daily(self):
        from morning.sheets import Target
        key = f"revenue-daily:{self.day}"
        rows = [[2210590, 59700, 76]]
        runner = RevenueRunner(self.repo, self.state, self.folder, self.day, False,
                               lambda *args, **kwargs: None)
        self.assertTrue(runner.write(key, rows, {}, cell=Target(self.repo.daily_sheet, 43, 24, 1, 3)))
        return key, rows, runner

    def test_completed_xyz_record_moves_to_ab_ad_without_touching_old_cells(self):
        key, rows, runner = self.legacy_daily()
        old = [self.repo.cells[self.repo.daily_sheet, 43, col] for col in (24, 25, 26)]
        self.assertTrue(self.run_job())
        self.assertEqual([self.repo.cells[self.repo.daily_sheet, 43, col] for col in (28, 29, 30)], rows[0])
        self.assertEqual([self.repo.cells[self.repo.daily_sheet, 43, col] for col in (24, 25, 26)], old)
        self.assertEqual(self.state.get(self.repo.id, key)[1]["target"]["col"], 28)
        ranges = [json.loads(p.read_text(encoding="utf-8"))["range"]
                  for p in (self.folder / "revenue-backups").glob("*.json")]
        self.assertIn(f"'{self.repo.daily_sheet}'!X43:Z43", ranges)
        self.assertIn(f"'{self.repo.daily_sheet}'!AB43:AD43", ranges)
        count = len(self.repo.writes)
        self.assertTrue(self.run_job())
        self.assertEqual(len(self.repo.writes), count)

    def test_pending_xyz_write_does_not_redirect_or_touch_old_or_new_cells(self):
        from morning.sheets import Target
        key, rows, runner = self.legacy_daily()
        _, details = self.state.get(self.repo.id, key)
        self.state.save(self.repo.id, key, "WRITE_PENDING", details)
        count = len(self.repo.writes)
        with self.assertRaisesRegex(RoutineError, "REVENUE_TARGET_CHANGED_PENDING"):
            runner.write(key, rows, {}, cell=Target(self.repo.daily_sheet, 43, 28, 1, 3))
        self.assertEqual(len(self.repo.writes), count)
        self.assertEqual(self.state.get(self.repo.id, key)[0], "WRITE_PENDING")
        self.assertNotIn((self.repo.daily_sheet, 43, 28), self.repo.cells)

    def test_existing_new_destination_conflict_preserves_previous_ledger(self):
        from morning.sheets import Target
        key, rows, runner = self.legacy_daily()
        self.repo.cells[self.repo.daily_sheet, 43, 28] = 123
        with self.assertRaisesRegex(RoutineError, "REVENUE_EXISTING_CONFLICT"):
            runner.write(key, rows, {}, cell=Target(self.repo.daily_sheet, 43, 28, 1, 3))
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 28], 123)
        self.assertEqual(self.state.get(self.repo.id, key)[1]["target"]["col"], 24)

    def test_full_run_preserves_order_and_changes_delivery_only(self):
        self.assertTrue(self.run_job())
        sheet = self.repo.order_sheet
        self.assertEqual(self.repo.cells[sheet, 2, 3], "스마트스토어")
        self.assertEqual(self.repo.cells[sheet, 3, 3], "도착보장")
        self.assertEqual(self.repo.cells[sheet, 3, 11], "스마트스토어 상품명 유지")
        self.assertEqual(self.repo.cells[sheet, 2, 5], "000123456789012345")
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 28], 2210590)
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 29], 59700)
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 30], 76)
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 13], 123)
        count = len(self.repo.writes)
        self.assertTrue(self.run_job())
        self.assertEqual(len(self.repo.writes), count)

    def test_verified_empty_delivery(self):
        key = Source("fulfillment", self.day).key
        self.files.pop(key)
        self.empty.append(key)
        self.status[key] = "EMPTY"
        self.save_indexes()
        self.assertTrue(self.run_job())
        self.assertEqual(self.report[f"revenue-fulfillment:{self.day}"]["status"], "EMPTY")

    def test_missing_delivery_still_posts_orders_and_daily(self):
        key = Source("fulfillment", self.day).key
        self.files.pop(key)
        self.status.pop(key)
        self.save_indexes()
        self.assertFalse(self.run_job())
        self.assertEqual(self.repo.cells[self.repo.order_sheet, 2, 3], "스마트스토어")
        self.assertEqual(self.report[f"revenue-file-fulfillment:{self.day}"]["status"], "FAILED")

    def test_missing_account_does_not_write_daily(self):
        self.files.pop(Source("sales", self.day, "MITCHU").key)
        self.save_indexes()
        self.assertFalse(self.run_job())
        self.assertNotIn((self.repo.daily_sheet, 43, 28), self.repo.cells)

    def test_dry_run_does_not_write_or_save_ledger(self):
        self.assertTrue(self.run_job(True))
        self.assertEqual(self.repo.writes, [])
        self.assertEqual(self.state.get(self.repo.id, f"revenue-orders:{self.day}"), (None, {}))

    def test_formula_protection(self):
        self.repo.cells[self.repo.daily_sheet, 43, 28] = "=1"
        self.assertFalse(self.run_job())
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 28], "=1")

    def test_changed_file_is_not_duplicated(self):
        self.assertTrue(self.run_job())
        self.orders[7] = 999
        self.add(Source("orders", self.day), [HEADERS, self.orders])
        self.save_indexes()
        self.assertFalse(self.run_job())
        self.assertEqual(self.report[f"revenue-orders:{self.day}"]["status"], "FAILED")
        self.assertEqual(len(self.repo.used(self.repo.order_sheet, 2, 2, 1)), 2)

    def test_retry_after_remote_write_but_lost_response(self):
        original = self.repo.write_values
        failed = False
        def write(target, rows):
            nonlocal failed
            original(target, rows)
            if not failed:
                failed = True
                raise RoutineError("GOOGLE_WRITE_FAILED")
        self.repo.write_values = write
        self.assertFalse(self.run_job())
        self.repo.write_values = original
        self.assertTrue(self.run_job())
        self.assertEqual(len(self.repo.used(self.repo.order_sheet, 2, 2, 1)), 2)

    def test_month_and_year_boundary_use_target_date(self):
        for target in (date(2026, 11, 30), date(2025, 12, 31)):
            runner = RevenueRunner(self.repo, self.state, self.folder, target, True, lambda *a, **k: None)
            self.assertEqual(runner.order_sheet, f"플토 {target:%Y%m}")
            self.assertEqual(runner.daily_sheet, f"★일매출★{target:%y}년{target.month}월")

    def test_sales_multiday_negative_and_summary(self):
        source = Source("sales", self.day - timedelta(days=1), "BOMNAL", self.day)
        path = self.add(source, [
            ["옵션 ID", "판매방식", "매출(원)", "판매량", "날짜"],
            ["1", "로켓그로스", "₩1,000", 2, self.day],
            ["2", "로켓그로스", "-300원", -1, self.day],
            ["3", "로켓그로스", 9999, 10, self.day - timedelta(days=1)],
            ["합계", "전체", 10699, 11, self.day],
        ])
        self.files.pop(Source("sales", self.day, "BOMNAL").key)
        self.save_indexes()
        item = find_collected(self.root, self.folder, "sales", self.day, "BOMNAL")
        result = rocket_totals(item, self.day)
        self.assertEqual((result["sales"], result["quantity"]), (700, 1))

    def test_sales_zero_is_not_missing(self):
        self.add(Source("sales", self.day, "BOMNAL"), [
            ["옵션 ID", "판매방식", "매출(원)", "판매량"],
            ["1", "판매자배송", 500, 1]])
        self.save_indexes()
        self.assertTrue(self.run_job())
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 28], 0)

    def test_only_orders_available(self):
        self.files = {key: value for key, value in self.files.items() if key.startswith("orders:")}
        self.save_indexes()
        self.assertFalse(self.run_job())
        self.assertEqual(self.repo.cells[self.repo.order_sheet, 2, 3], "스마트스토어")
        self.assertNotIn((self.repo.daily_sheet, 43, 28), self.repo.cells)

    def test_sales_schema_and_corruption_do_not_become_zero(self):
        source = Source("sales", self.day, "BOMNAL")
        for rows in (
            [["옵션 ID", "판매방식", "다른금액", "판매량"], ["1", "로켓그로스", 100, 1]],
            [["옵션 ID", "판매방식", "매출(원)", "판매량"], ["1", "알수없음", 100, 1]],
        ):
            self.add(source, rows)
            self.save_indexes()
            self.assertFalse(self.run_job())
            self.assertNotIn((self.repo.daily_sheet, 43, 28), self.repo.cells)
        (self.folder / self.files[source.key]).write_text("corrupted", encoding="utf-8")
        self.assertFalse(self.run_job())
        self.assertEqual(self.report[f"revenue-file-bomnal:{self.day}"]["status"], "FAILED")

    def test_manual_conflict_is_not_appended(self):
        self.repo.cells[self.repo.order_sheet, 2, 2] = serial(self.day)
        self.repo.cells[self.repo.order_sheet, 2, 3] = "다른 주문"
        with self.assertRaises(RoutineError):
            self.run_job()
        self.assertEqual(self.repo.writes, [])

    def test_outside_source_dates_are_rejected(self):
        self.orders[0] = self.day - timedelta(days=1)
        self.add(Source("orders", self.day), [HEADERS, self.orders])
        self.save_indexes()
        self.assertFalse(self.run_job())
        self.assertEqual(self.report[f"revenue-file-orders:{self.day}"]["status"], "FAILED")

    def test_existing_manual_data_can_be_verified(self):
        for row_number, values in enumerate((self.orders, self.delivery), 2):
            for col, value in enumerate(values, 2):
                self.repo.cells[self.repo.order_sheet, row_number, col] = (
                    serial(value) if isinstance(value, date) else
                    "도착보장" if row_number == 3 and col == 3 else None if value == "" else value)
        self.assertTrue(self.run_job())
        self.assertEqual(len(self.repo.used(self.repo.order_sheet, 2, 2, 1)), 2)

    def test_actual_sheet_header_dates_and_indirect_delivery_formula(self):
        self.repo.cells.pop((self.repo.order_sheet, 1, 17))
        self.repo.cells[self.repo.daily_sheet, 13, 16] = "도착보장"
        self.repo.cells[self.repo.daily_sheet, 43, 16] = (
            "=SUMIFS('플토 202611'!$I:$I,'플토 202611'!$A:$A,$A43,'플토 202611'!$C:$C,P$13)")
        self.orders[0] = "2026-11-30 12:06:28"
        changed_headers = [*HEADERS[:15], "배송메세지"]
        self.add(Source("orders", self.day), [changed_headers, self.orders])
        self.add(Source("fulfillment", self.day), [changed_headers, self.delivery])
        self.save_indexes()
        from datetime import datetime
        for row_number, values in enumerate((self.orders, self.delivery), 2):
            for col, value in enumerate(values, 2):
                if col == 2:
                    value = serial(datetime.fromisoformat(value)) if isinstance(value, str) else serial(value)
                elif row_number == 3 and col == 3:
                    value = "도착보장"
                elif value == "":
                    value = None
                self.repo.cells[self.repo.order_sheet, row_number, col] = value
        self.assertTrue(self.run_job(True))
        self.assertEqual(self.repo.writes, [])
        self.assertEqual(self.report[f"revenue-orders:{self.day}"]["status"], "SKIPPED_DUPLICATE")

    def test_delivery_message_header_spelling_alias(self):
        self.repo.cells[self.repo.order_sheet, 1, 17] = "배송메시지"
        changed = [*HEADERS[:15], "배송메세지"]
        self.add(Source("orders", self.day), [changed, self.orders])
        self.add(Source("fulfillment", self.day), [changed, self.delivery])
        self.save_indexes()
        self.assertTrue(self.run_job(True))

    def test_matching_effective_daily_values_preserve_manual_formula(self):
        from morning.sheets import Target
        self.repo.cells[self.repo.daily_sheet, 43, 30] = "=73+3"
        target = Target(self.repo.daily_sheet, 43, 28, 1, 3)
        self.repo.verify_values = lambda t, rows: rows == [[2210590, 59700, 76]]
        runner = RevenueRunner(self.repo, self.state, self.folder, self.day, True,
                               lambda *args, **kwargs: None)
        self.assertTrue(runner.write("manual-formula", [[2210590, 59700, 76]], {}, cell=target))
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 30], "=73+3")
        self.assertEqual(self.repo.writes, [])

    def test_daily_summary_date_is_excluded(self):
        self.repo.grids[self.repo.daily_sheet]["properties"]["gridProperties"]["frozenRowCount"] = 13
        self.repo.cells[self.repo.daily_sheet, 2, 1] = serial(self.day)
        self.assertTrue(self.run_job())
        self.assertEqual(self.repo.cells[self.repo.daily_sheet, 43, 30], 76)
        self.assertNotIn((self.repo.daily_sheet, 2, 28), self.repo.cells)

    def test_unkeyed_shipping_template_cells_are_backed_up(self):
        self.repo.cells[self.repo.order_sheet, 2, 16] = 9
        self.repo.cells[self.repo.order_sheet, 2, 17] = "이전 배송값"
        self.assertTrue(self.run_job())
        self.assertTrue(list((self.folder / "revenue-backups").glob("*.json")))
        self.assertEqual(self.repo.cells[self.repo.order_sheet, 2, 16], 1)


if __name__ == "__main__":
    unittest.main()
