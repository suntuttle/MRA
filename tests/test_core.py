from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from morning.core import ALIASES, BusinessCalendar, SHEETS, Source, expected_sources, read_export, serial
from morning.runner import Runner
from morning.sheets import rectangle
from morning.state import RunState


TODAY = date(2026, 11, 5)
YESTERDAY = date(2026, 11, 4)


def make_excel(path, rows, name="Sheet"):
    path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = name
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    return path


class CoreTests(unittest.TestCase):
    def test_profile_cookie_recovery_preserves_current_and_discards_expired(self):
        from morning.browser import recoverable_cookies

        def cookie(name, value, expiry):
            return {"name": name, "value": value, "domain": "example.test",
                    "path": "/", "expires": expiry}

        saved = [cookie("rotated", "old", 200), cookie("expired", "old", 50),
                 cookie("missing", "saved", 200), cookie("session", "saved", -1)]
        current = [cookie("rotated", "new", 300)]
        self.assertEqual([c["name"] for c in recoverable_cookies(saved, current, 100)],
                         ["missing", "session"])
    def test_calendar(self):
        self.assertEqual(BusinessCalendar().sales_dates(TODAY), [YESTERDAY])
        monday = date(2026, 11, 9)
        self.assertEqual(BusinessCalendar().sales_dates(monday), [date(2026, 11, i) for i in (6, 7, 8)])
        calendar = BusinessCalendar(frozenset({date(2026, 11, 6)}))
        self.assertEqual(calendar.sales_dates(monday), [date(2026, 11, i) for i in (5, 6, 7, 8)])

    def test_filter_zero_only(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for kind, name, tab, header, values in (
                ("sales", "SELLER_INSIGHTS_VENDOR_ITEM_METRICS_0.xlsx", "vendor item metrics", "판매량", [5, 0, -1, 3]),
                ("inventory", "inventory_health_sku_info_0.xlsx", "Excel Data", "판매가능재고 (실시간 기준)", [0, 1, 10, 0, -2]),
            ):
                path = make_excel(root / name, [[], ["옵션 ID", header], *[["0001", value] for value in values]], tab)
                result = read_export(path, Source(kind, YESTERDAY, "BOMNAL"))
                self.assertEqual(result.source_count, len(values))
                self.assertEqual(result.rows, [["0001", value] for value in values if value])

    def test_sku_dynamic_rows_with_gap(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "재고관리_0.xlsx"
            for count in (100, 500, 1000):
                rows = [["SKU코드", "상품명", "수량"], *[[str(i), "상품", 1] for i in range(count)]]
                rows[5] = []
                make_excel(path, [*rows, [None, "꼬리"]])
                result = read_export(path, Source("office", TODAY))
                self.assertEqual(len(result.rows), count)
                self.assertEqual(result.rows[4], [None] * 3)
                self.assertEqual(result.rows[-1][0], str(count - 1))

    def test_inventory_two_tier_header(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "inventory_health_sku_info_0.xlsx"
            header = ["No.", "등록상품 ID", "옵션 ID", "SKU ID", "등록상품명", "옵션명",
                      "상품등급", "판매가능재고 (실시간 기준)", "입고예정재고(실시간 기준)",
                      "아이템위너", "최근 매출 (번들 매출 제외)", None, "최근 판매수량", None]
            subheader = [None] * 10 + ["지난 7일", "지난 30일"] * 2
            row = [1, "00001", "00002", "00003", "상품", "옵션", "등급", 5, 0, "", 1, 2, 3, 4]
            make_excel(path, [header, subheader, row], "Excel Data")
            result = read_export(path, Source("inventory", TODAY, "BOMNAL"))
            self.assertEqual(result.source_count, 1)
            self.assertEqual(result.rows[0][:4], row[:4])
            self.assertEqual(result.width, 14)


class MemorySheets:
    id = "test"

    def __init__(self):
        self.grids = {SHEETS["timestamp"]: {"merges": [{
            "startRowIndex": 1, "endRowIndex": 4,
            "startColumnIndex": 29, "endColumnIndex": 33,
        }]}}
        self.cells = {(SHEETS["inventory"], 2, 2): "old",
                      (SHEETS["inventory"], 29, 7): "old tail",
                      (SHEETS["inventory"], 3, 1): "=1",
                      (SHEETS["fulfillment"], 2, 1): "=2"}
        self.writes = []

    def used(self, sheet, row, col, width=None):
        locations = [(r, c) for (s, r, c), value in self.cells.items()
                     if s == sheet and r >= row and c >= col and value is not None
                     and (width is None or c < col + width)]
        if not locations:
            return []
        return [[self.cells.get((sheet, r, c)) for c in range(col, max(c for _, c in locations) + 1)]
                for r in range(row, max(r for r, _ in locations) + 1)]

    def snapshot(self, target, formulas=False):
        return [[self.cells.get((target.sheet, target.row + r, target.col + c))
                 for c in range(target.width)] for r in range(target.height)]

    def write_values(self, target, rows):
        self.writes.append(target)
        for r, row in enumerate(rows, target.row):
            for c, value in enumerate(row, target.col):
                self.cells[target.sheet, r, c] = value

    def write_ranges(self, updates):
        for target, rows in updates:
            self.write_values(target, rows)

    def verify_values(self, target, rows):
        return self.snapshot(target) == rectangle(rows, target.height, target.width)


class WorkflowTests(unittest.TestCase):
    def test_inventory_overwrites_formulas_and_retries_without_rewriting(self):
        sheet = SHEETS["inventory"]
        self.repo.cells[sheet, 3, 31] = "=sum(AB3:AD3)"
        self.repo.cells[sheet, 29, 31] = "=sum(AB29:AD29)"
        self.assertTrue(self.run_workflow()[0])
        self.assertIsNone(self.repo.cells[sheet, 3, 31])
        self.assertIsNone(self.repo.cells[sheet, 29, 31])
        self.assertIsNone(self.repo.cells[sheet, 29, 7])
        count = len(self.repo.writes)
        self.assertTrue(self.run_workflow()[0])
        self.assertEqual(len(self.repo.writes), count)

    def test_playauto_monday_collects_friday_through_sunday(self):
        for today, days in ((date(2026, 11, 16), [13, 14, 15]), (date(2026, 11, 17), [16])):
            sources = expected_sources(today, BusinessCalendar())
            for kind in ("orders", "fulfillment"):
                tasks = [s for s in sources if s.kind == kind]
                self.assertEqual(len(tasks), 1)
                self.assertEqual(tasks[0].query_date, date(2026, 11, days[0]))
                self.assertEqual(tasks[0].end_date, date(2026, 11, days[-1]))

    def test_fulfillment_range_and_empty_day(self):
        source = Source("fulfillment", date(2026, 11, 13), query_end=date(2026, 11, 15))
        path = self.root / "매출관리_range.xlsx"
        make_excel(path, [["결제완료일", "주문번호"],
                         [date(2026, 11, 13), "fri"], [date(2026, 11, 14), "sat"]])
        parsed = read_export(path, source)
        with RunState(self.root / "db") as state:
            runner = Runner(self.root, TODAY, state, self.repo, SHEETS,
                            dry_run=False, confirm_inventory=lambda _: True)
            self.assertTrue(runner.publish_fulfillment(source, parsed.rows, {}, parsed.width))
            self.assertEqual(runner.report["tasks"]["fulfillment:2026-11-15"]["status"], "EMPTY")
            before = len(self.repo.writes)
            self.assertTrue(runner.publish_fulfillment(source, parsed.rows, {}, parsed.width))
            self.assertEqual(len(self.repo.writes), before)

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.sources = expected_sources(TODAY, BusinessCalendar())
        self.repo = MemorySheets()
        self.inputs = {}
        for source in self.sources:
            if source.kind == "office":
                name, tab, rows = "재고관리_x.xlsx", "Sheet", [["SKU코드", "상품명", "수량"], ["0001", "상품", 3]]
            elif source.kind in {"orders", "fulfillment"}:
                name, tab = "매출관리_x.xlsx", "Sheet"
                rows = [["결제완료일", *[f"열 {i}" for i in range(15)]],
                        *[[YESTERDAY, *range(15)] for _ in range(6)]]
            elif source.kind == "inventory":
                name, tab = "inventory_health_sku_info_x.xlsx", "Excel Data"
                count = 11 if source.account == "BOMNAL" else 15
                rows = [["옵션 ID", "판매가능재고 (실시간 기준)"], *[[str(i), i + 1] for i in range(count)]]
            else:
                name, tab = "SELLER_INSIGHTS_VENDOR_ITEM_METRICS_x.xlsx", "vendor item metrics"
                rows = [["옵션 ID", "판매량"], ["0001", 5], ["0002", 0], ["0003", -1]]
            relative = source.folder / name
            make_excel(self.root / relative, rows, tab)
            self.inputs[source.key] = relative.as_posix()

    def run_workflow(self, dry_run=False, allow=True):
        with RunState(self.root / "db") as state:
            runner = Runner(self.root, TODAY, state, self.repo, SHEETS, dry_run=dry_run,
                            confirm_inventory=lambda _: allow)
            return runner.execute(self.sources, self.inputs, False), runner.report["tasks"]

    def test_force_sales_replaces_only_matching_account_and_date(self):
        source = next(s for s in self.sources if s.kind == "sales" and s.account == "BOMNAL")
        sheet = SHEETS["sales"]
        account = ALIASES[source.account]
        day = serial(source.query_date)
        for index, owner, value in ((2, account, day), (3, "other", day),
                                    (4, account, day), (5, account, day - 1)):
            self.repo.cells.update({(sheet, index, 1): owner, (sheet, index, 2): value,
                                    (sheet, index, 3): "old"})
        self.repo.write_ranges = lambda updates: [self.repo.write_values(*update) for update in updates]
        with RunState(self.root / "db") as state:
            for run_name, values in (("first", ["new"]), ("second", ["a", "b", "c"])):
                folder = self.root / run_name
                folder.mkdir()
                runner = Runner(folder, TODAY, state, self.repo, SHEETS, dry_run=False,
                                confirm_inventory=lambda _: True, force_test=True)
                rows = [[account, day, value] for value in values]
                self.assertTrue(runner.replace_day(source, rows, {"sha256": "daily-file"}, 3))
                self.assertEqual(self.repo.cells[sheet, 3, 3], "old")
                self.assertEqual(self.repo.cells[sheet, 5, 3], "old")
                self.assertIsNone(self.repo.cells[sheet, 4, 3])
                self.assertEqual(len(list((folder / "backups").glob("*.json"))), 1)
                before = len(self.repo.writes)
                self.assertTrue(runner.replace_day(source, rows, {"sha256": "combined-file"}, 3))
                self.assertEqual(len(self.repo.writes), before)
        self.assertEqual([self.repo.cells[sheet, row, 3] for row in (2, 6, 7)], ["a", "b", "c"])

    def test_timestamp_new_title_row_uses_ad3_and_preserves_title(self):
        self.repo.grids[SHEETS["timestamp"]]["merges"] = [
            {"startRowIndex": 1, "endRowIndex": 2, "startColumnIndex": 0, "endColumnIndex": 86},
            {"startRowIndex": 2, "endRowIndex": 4, "startColumnIndex": 29, "endColumnIndex": 33},
        ]
        self.repo.cells[(SHEETS["timestamp"], 2, 1)] = "title"
        success, tasks = self.run_workflow()
        self.assertTrue(success)
        self.assertEqual(tasks[f"timestamp:{TODAY}"]["written_range"], "'❤️메인❤️'!AD3:AD3")
        self.assertEqual(self.repo.cells[(SHEETS["timestamp"], 2, 1)], "title")
        self.assertNotIn((SHEETS["timestamp"], 2, 30), self.repo.cells)

    def test_timestamp_unknown_merge_stays_blocked(self):
        self.repo.grids[SHEETS["timestamp"]]["merges"] = [
            {"startRowIndex": 1, "endRowIndex": 4, "startColumnIndex": 29, "endColumnIndex": 34},
        ]
        success, tasks = self.run_workflow()
        self.assertFalse(success)
        self.assertEqual(tasks[f"timestamp:{TODAY}"]["error_code"], "TIMESTAMP_MERGE_MISMATCH")
        self.assertNotIn((SHEETS["timestamp"], 2, 30), self.repo.cells)

    def test_success_readback_and_idempotence(self):
        success, _ = self.run_workflow()
        self.assertTrue(success)
        self.assertIsInstance(self.repo.cells[SHEETS["inventory"], 1, 2], float)
        self.assertRegex(self.repo.cells[SHEETS["sales"], 1, 1],
                             r'^\d{4}\. \d{1,2}\. \d{1,2} (오전|오후) \d{1,2}:\d{2}:\d{2}  $')
        inventory = SHEETS["inventory"]
        self.assertEqual(self.repo.cells[inventory, 2, 2], "old")
        self.assertEqual(next(target.row for target in self.repo.writes
                              if target.sheet == inventory and target.col == 2), 3)
        self.assertEqual([self.repo.cells[inventory, i, 2] for i in range(3, 29)], ["봄날"] * 11 + ["믿추"] * 15)
        self.assertIsNone(self.repo.cells[inventory, 29, 7])
        self.assertEqual(self.repo.cells[inventory, 3, 1], "=1")
        n_sales = next(target for target in self.repo.writes if target.sheet == SHEETS["fulfillment"])
        self.assertEqual(n_sales.a1, "'N판매'!B2:Q7")
        self.assertEqual(self.repo.cells[SHEETS["fulfillment"], 2, 1], "=2")
        self.assertEqual(self.repo.cells[SHEETS["sales"], 2, 2], serial(YESTERDAY))
        self.assertEqual(self.repo.writes[-1].sheet, SHEETS["timestamp"])
        count = len(self.repo.writes)
        success, tasks = self.run_workflow()
        self.assertTrue(success)
        self.assertEqual(tasks[f"sales:BOMNAL:{YESTERDAY}"]["status"], "SKIPPED_DUPLICATE")
        self.assertEqual(len(self.repo.writes), count)

    def test_office_inventory_shrink_clears_previous_tail(self):
        sheet = SHEETS["office"]
        self.repo.cells[sheet, 3, 9] = "old SKU"
        self.repo.cells[sheet, 3, 10] = "old product"
        self.repo.cells[sheet, 3, 11] = 8
        self.repo.cells[sheet, 3, 12] = "=1"
        self.assertTrue(self.run_workflow()[0])
        self.assertEqual([self.repo.cells[sheet, 3, col] for col in (9, 10, 11)], [None]*3)
        self.assertEqual(self.repo.cells[sheet, 3, 12], "=1")

    def test_missing_inventory_blocks_replace_and_timestamp(self):
        self.inputs.pop(f"inventory:MITCHU:{TODAY}")
        success, tasks = self.run_workflow()
        self.assertFalse(success)
        self.assertEqual(tasks[f"inventory-replace:{TODAY}"]["error_code"], "INCOMPLETE_INVENTORY")
        self.assertNotIn(SHEETS["inventory"], [target.sheet for target in self.repo.writes])
        self.assertNotIn(SHEETS["timestamp"], [target.sheet for target in self.repo.writes])

    def test_auth_failure_is_blocked_and_never_writes(self):
        errors = {source.key: "AUTH_MANUAL_REQUIRED" for source in self.sources}
        with RunState(self.root / "db") as state:
            runner = Runner(self.root, TODAY, state, self.repo, SHEETS,
                            dry_run=False, confirm_inventory=lambda _: True)
            self.assertFalse(runner.execute(self.sources, {}, False, source_errors=errors))
            for source in self.sources:
                task = runner.report["tasks"][source.key]
                self.assertEqual(task["status"], "BLOCKED")
                self.assertEqual(task["error_code"], "AUTH_MANUAL_REQUIRED")
            self.assertEqual(runner.report["tasks"][f"inventory-replace:{TODAY}"]["status"], "BLOCKED")
        self.assertEqual(self.repo.writes, [])

    def test_existing_date_from_manual_run_blocks_duplicate_append(self):
        self.repo.cells[SHEETS["sales"], 2, 1] = "봄날"
        self.repo.cells[SHEETS["sales"], 2, 2] = serial(YESTERDAY)
        self.repo.cells[SHEETS["fulfillment"], 2, 2] = serial(YESTERDAY) + 0.5
        success, tasks = self.run_workflow()
        self.assertFalse(success)
        for key in (f"sales:BOMNAL:{YESTERDAY}", f"fulfillment:{YESTERDAY}"):
            self.assertEqual(tasks[key]["error_code"], "EXISTING_DATE_REVIEW_REQUIRED")
        self.assertEqual(self.repo.cells[SHEETS["sales"], 2, 1], "봄날")
        self.assertNotIn(SHEETS["fulfillment"], [target.sheet for target in self.repo.writes])

    def test_dry_run_and_inventory_guard(self):
        success, planned = self.run_workflow(dry_run=True)
        self.assertTrue(success)
        self.assertEqual(planned[f"sales:BOMNAL:{YESTERDAY}"]["target"]["row"], 2)
        self.assertEqual(planned[f"sales:MITCHU:{YESTERDAY}"]["target"]["row"], 4)
        self.assertEqual(self.repo.writes, [])
        success, tasks = self.run_workflow(allow=False)
        self.assertFalse(success)
        self.assertEqual(tasks[f"inventory-replace:{TODAY}"]["status"], "NEEDS_CONFIRMATION")
        self.assertNotIn(SHEETS["inventory"], [target.sheet for target in self.repo.writes])

    def test_resume_after_remote_write_succeeded_but_response_failed(self):
        from morning.core import RoutineError

        original = self.repo.write_values

        def interrupted(target, rows):
            original(target, rows)
            if target.sheet == SHEETS["fulfillment"]:
                raise RoutineError("GOOGLE_WRITE_FAILED")

        self.repo.write_values = interrupted
        self.assertFalse(self.run_workflow()[0])
        self.repo.write_values = original
        self.assertTrue(self.run_workflow()[0])
        self.assertEqual(sum(t.sheet == SHEETS["fulfillment"] for t in self.repo.writes), 1)

    def test_pending_sales_blocks_later_writes_to_same_tab(self):
        from morning.core import RoutineError

        original = self.repo.write_values

        def interrupted(target, rows):
            if target.sheet == SHEETS["sales"]:
                raise RoutineError("GOOGLE_WRITE_FAILED")
            original(target, rows)

        self.repo.write_values = interrupted
        success, tasks = self.run_workflow()
        self.assertFalse(success)
        self.assertEqual(tasks[f"sales:MITCHU:{YESTERDAY}"]["error_code"], "EARLIER_SHEET_WRITE_PENDING")
        self.repo.write_values = original
        self.assertTrue(self.run_workflow()[0])

