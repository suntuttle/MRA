"""One-time, backed-up repair of metric text in the configured spreadsheet."""
from datetime import datetime
from pathlib import Path
import json
import time
import sys
from zoneinfo import ZoneInfo
from openpyxl import load_workbook

import yaml
from .core import atomic_json, is_identifier, numeric_value
from .sheets import GoogleSheetsRepository, Target, extended_value


def main():
    settings = yaml.safe_load(Path('config.yaml').read_text(encoding='utf-8'))['google']
    repo = GoogleSheetsRepository.connect(settings['spreadsheet_id'], settings['credentials_path'])
    folder = Path('data/repairs') / datetime.now().strftime('%Y%m%d-%H%M%S')
    apply = '--apply' in sys.argv
    if apply:
        folder.mkdir(parents=True)
    summary = {'spreadsheet_id': repo.id, 'sheets': {}}
    for kind, start, end, first in [('inventory', 10, 32, 3), ('sales', 9, 21, 2)]:
        sheet = settings['sheets'][kind]
        headers = repo.read_range(Target(sheet, 1, 1, 1, end).a1, formulas=True)
        protected = {i + 1 for i, h in enumerate(headers[0] if headers else []) if is_identifier(h)}
        if kind == 'inventory':
            # The destination contains summary/formula headers. Validate the
            # original export layout rather than infer IDs from that summary.
            source = Path('D:/Users/pado9un/Downloads/inventory_health_sku_info_20261105062934.xlsx')
            wb = load_workbook(source, read_only=True, data_only=True)
            try:
                source_headers = list(next(wb['Excel Data'].values))
            finally:
                wb.close()
            source_ids = {i + 3 for i, h in enumerate(source_headers) if is_identifier(h)}
            if source_ids != {4, 5, 6} or source_headers[7] != '판매가능재고 (실시간 기준)':
                raise RuntimeError('SOURCE_HEADER_REVIEW_REQUIRED')
            protected |= source_ids
        elif not {3, 6}.issubset(protected):
            raise RuntimeError('SALES_ID_HEADER_REVIEW_REQUIRED')
        if protected & set(range(start, end + 1)):
            raise RuntimeError('ID_INSIDE_METRIC_RANGE')
        last = repo.grid(sheet)['gridProperties']['rowCount']
        changes = []
        # Read formulas so a calculated cell can never be overwritten by its result.
        for row in range(first, last + 1, 2000):
            values = repo.read_range(Target(sheet, row, start, min(2000, last-row+1), end-start+1).a1, formulas=True)
            for r, cells in enumerate(values, row):
                for c, old in enumerate(cells, start):
                    new = numeric_value(old) if c not in protected else old
                    if isinstance(old, str) and isinstance(new, (int, float)):
                        changes.append({'row': r, 'col': c, 'before': old, 'after': new})
        old_stamp = repo.snapshot(Target(sheet, 1, 1, 1, 1), formulas=True)
        print(kind, 'PLAN', len(changes), 'protected header columns', sorted(protected), flush=True)
        if not apply:
            continue
        if len(changes) > 2000:
            raise RuntimeError('REPAIR_SCOPE_CHANGED_REVIEW_REQUIRED')
        atomic_json(folder / f'{kind}-before.json', {'sheet': sheet, 'a1': old_stamp, 'changes': changes})
        for offset in range(0, len(changes), 500):
            batch = changes[offset:offset+500]
            # Recheck every affected cell immediately before its update.
            ranges = [Target(sheet, x['row'], x['col'], 1, 1).a1 for x in batch]
            current = repo.api.values().batchGet(spreadsheetId=repo.id, ranges=ranges,
                                                valueRenderOption='FORMULA').execute()['valueRanges']
            if any(v.get('values', [[None]])[0][0] != x['before'] for x, v in zip(batch, current)):
                raise RuntimeError('CONCURRENT_EDIT_DETECTED')
            requests = [{'updateCells': {'start': {'sheetId': repo.grid(sheet)['sheetId'],
                         'rowIndex': x['row']-1, 'columnIndex': x['col']-1},
                         'rows': [{'values': [extended_value(x['after'])]}], 'fields': 'userEnteredValue'}} for x in batch]
            repo.api.batchUpdate(spreadsheetId=repo.id, body={'requests': requests}).execute(num_retries=0)
            checked = repo.api.values().batchGet(spreadsheetId=repo.id, ranges=ranges,
                                                valueRenderOption='UNFORMATTED_VALUE').execute()['valueRanges']
            if any(v.get('values') != [[x['after']]] for x, v in zip(batch, checked)):
                raise RuntimeError('REPAIR_VERIFY_FAILED')
            time.sleep(1.1)
        now = datetime.now(ZoneInfo('Asia/Seoul'))
        stamp = f'{now.year}. {now.month}. {now.day} {"오전" if now.hour < 12 else "오후"} {now.hour % 12 or 12}:{now.minute:02}:{now.second:02}  '
        target = Target(sheet, 1, 1, 1, 1)
        repo.write_values(target, [[stamp]])
        if not repo.verify_values(target, [[stamp]]):
            raise RuntimeError('TIMESTAMP_VERIFY_FAILED')
        summary['sheets'][kind] = {'converted_cells': len(changes), 'timestamp': stamp}
        atomic_json(folder / 'result.json', summary)
        print(kind, len(changes), 'VERIFIED', flush=True)
    print(json.dumps({'backup': str(folder), **summary}, ensure_ascii=False))


if __name__ == '__main__':
    main()
