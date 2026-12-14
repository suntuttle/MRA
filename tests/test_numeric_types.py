from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook
from morning.core import Source, read_export, numeric_value


class NumericTypesTests(unittest.TestCase):
    def test_requested_ranges_and_identifier_exception(self):
        for kind, prefix, tab, start, end, filter_name in (
            ('inventory', 'inventory_health_sku_info_', 'Excel Data', 7, 29, '판매가능재고 (실시간 기준)'),
            ('sales', 'SELLER_INSIGHTS_VENDOR_ITEM_METRICS_', 'vendor item metrics', 6, 18, '판매량'),
        ):
            with self.subTest(kind=kind), TemporaryDirectory() as directory:
                path = Path(directory) / (prefix + 'test.xlsx')
                wb = Workbook()
                ws = wb.active
                ws.title = tab
                headers = ['지표'] * 31
                headers[0] = filter_name
                headers[start + 1] = '옵션 ID'
                headers[start + 2] = '등록상품ID'
                ws.append(headers)
                values = ['40'] * 31
                values[0] = 1
                if kind == 'inventory':
                    headers[1:4] = ['등록상품 ID', '옵션 ID', 'SKU ID']
                    for column, name in enumerate(headers[1:4], 2):
                        ws.cell(1, column, name)
                    values[1:4] = ["'123456", "’000123", "＇12345678901234567"]
                values[start + 1] = "'000123456789012345"
                values[start + 2] = 12345
                ws.append(values)
                wb.save(path)
                wb.close()
                row = read_export(path, Source(kind, date(2026, 11, 7), 'BOMNAL')).rows[0]
                if kind == 'inventory':
                    self.assertEqual(row[1:4], [123456, '000123', '12345678901234567'])
                self.assertEqual(row[start], 40)
                self.assertEqual(row[end], 40)
                self.assertEqual(row[start + 1], '000123456789012345')
                self.assertEqual(row[start + 2], '12345')
                self.assertEqual(row[end + 1], '40')

    def test_plain_numbers_only(self):
        for raw, expected in [('40', 40), ("'40", 40), ('-1.25', -1.25), ('0', 0),
                              ('1,000', '1,000'), ('40%', '40%'), ('=40', '=40'), ('품절', '품절')]:
            self.assertEqual(numeric_value(raw), expected)
