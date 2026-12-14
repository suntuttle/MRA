from dataclasses import dataclass
from openpyxl.utils import get_column_letter

from .core import RoutineError, present
from .diagnostics import event, google_failure
import time


@dataclass(frozen=True)
class Target:
    sheet: str
    row: int
    col: int
    height: int
    width: int

    @property
    def a1(self):
        sheet = self.sheet.replace("'", "''")
        left = get_column_letter(self.col)
        right = get_column_letter(self.col + self.width - 1)
        return f"'{sheet}'!{left}{self.row}:{right}{self.row + self.height - 1}"


def rectangle(rows, height, width):
    return [
        [value if present(value) else None for value in (row + [None] * width)[:width]]
        for row in (rows + [[]] * height)[:height]
    ]


def extended_value(value):
    if value is None:
        return {}
    if isinstance(value, bool):
        kind = "boolValue"
    elif isinstance(value, (int, float)):
        kind = "numberValue"
    else:
        kind = "stringValue"
    return {"userEnteredValue": {kind: value}}


class GoogleSheetsRepository:
    def __init__(self, api, spreadsheet_id):
        self.api = api.spreadsheets()
        self.id = spreadsheet_id
        self.grids = {}
        self.refresh()

    @classmethod
    def connect(cls, spreadsheet_id, credentials_path):
        started = time.monotonic()
        event("Google 연결 시작", 문서=spreadsheet_id)
        try:
            import google.auth
            from googleapiclient.discovery import build

            from .runtime import read_google_credentials

            creds, _ = google.auth.load_credentials_from_dict(
                read_google_credentials(credentials_path),
                scopes=["https://www.googleapis.com/auth/spreadsheets"]
            )
            api = build("sheets", "v4", credentials=creds, cache_discovery=False)
            repo = cls(api, spreadsheet_id)
            event("Google 연결 완료", 문서=spreadsheet_id, 경과초=round(time.monotonic()-started, 2))
            return repo
        except Exception as error:
            google_failure("GOOGLE_AUTH_OR_ACCESS_FAILED", error, 문서=spreadsheet_id, 작업="연결")
            raise RoutineError("GOOGLE_AUTH_OR_ACCESS_FAILED") from None

    def refresh(self):
        started = time.monotonic()
        event("Google 문서 구조 조회 시작", 문서=self.id)
        try:
            response = self.api.get(
                spreadsheetId=self.id,
                fields="properties(title),sheets(properties(sheetId,title,gridProperties),merges)",
            ).execute()
            self.grids = {sheet["properties"]["title"]: sheet for sheet in response["sheets"]}
            self.title = response.get("properties", {}).get("title", "")
            event("Google 문서 구조 조회 완료", 문서=self.id, 시트수=len(self.grids), 경과초=round(time.monotonic()-started, 2))
        except Exception as error:
            google_failure("GOOGLE_READ_FAILED", error, 문서=self.id, 작업="문서 구조 조회", 경과초=round(time.monotonic()-started, 2))
            raise RoutineError("GOOGLE_READ_FAILED") from None

    def read_range(self, a1, formulas=False):
        started = time.monotonic()
        event("Google 범위 조회 시작", 문서=self.id, 범위=a1, 수식조회=formulas)
        try:
            values = self.api.values().get(
                spreadsheetId=self.id, range=a1,
                valueRenderOption="FORMULA" if formulas else "UNFORMATTED_VALUE",
                dateTimeRenderOption="SERIAL_NUMBER",
            ).execute().get("values", [])
            event("Google 범위 조회 완료", 문서=self.id, 범위=a1, 행수=len(values), 경과초=round(time.monotonic()-started, 2))
            return values
        except Exception as error:
            google_failure("GOOGLE_READ_FAILED", error, 문서=self.id, 작업="범위 조회", 범위=a1, 경과초=round(time.monotonic()-started, 2))
            raise RoutineError("GOOGLE_READ_FAILED") from None

    def grid(self, sheet):
        try:
            return self.grids[sheet]["properties"]
        except KeyError:
            raise RoutineError("TARGET_SHEET_MISSING") from None

    def used(self, sheet, row, col, width=None):
        grid = self.grid(sheet)["gridProperties"]
        width = width if width is not None else grid["columnCount"] - col + 1
        return self.read_range(Target(sheet, row, col, grid["rowCount"] - row + 1, width).a1, formulas=True)

    def snapshot(self, target, formulas=False):
        grid = self.grid(target.sheet)["gridProperties"]
        rows = min(target.height, grid["rowCount"] - target.row + 1)
        cols = min(target.width, grid["columnCount"] - target.col + 1)
        values = self.read_range(Target(target.sheet, target.row, target.col, rows, cols).a1, formulas) if rows > 0 and cols > 0 else []
        return rectangle(values, target.height, target.width)

    def write_values(self, target, rows):
        self.write_ranges([(target, rows)])

    def write_ranges(self, updates):
        props = self.grid(updates[0][0].sheet)
        grid = props["gridProperties"]
        sheet_id = props["sheetId"]
        requests = []
        for dimension, needed, current in (
            ("ROWS", max(t.row + t.height - 1 for t, _ in updates), grid["rowCount"]),
            ("COLUMNS", max(t.col + t.width - 1 for t, _ in updates), grid["columnCount"]),
        ):
            if needed > current:
                requests.append({"appendDimension": {
                    "sheetId": sheet_id, "dimension": dimension, "length": needed - current,
                }})
        for target, rows in updates:
            requests.append({"updateCells": {
            "range": {
                "sheetId": sheet_id,
                "startRowIndex": target.row - 1, "endRowIndex": target.row + target.height - 1,
                "startColumnIndex": target.col - 1, "endColumnIndex": target.col + target.width - 1,
            },
            "rows": [{"values": [extended_value(value) for value in row]} for row in rows],
            "fields": "userEnteredValue",
            }})
        started = time.monotonic()
        event("Google 쓰기 시작", 문서=self.id, 범위=[t.a1 for t, _ in updates])
        try:
            self.api.batchUpdate(spreadsheetId=self.id, body={"requests": requests}).execute(num_retries=0)
            event("Google 쓰기 요청 완료", 문서=self.id, 범위=[t.a1 for t, _ in updates], 경과초=round(time.monotonic()-started, 2))
        except Exception as error:
            google_failure("GOOGLE_WRITE_FAILED", error, 문서=self.id, 작업="쓰기", 범위=[t.a1 for t, _ in updates], 경과초=round(time.monotonic()-started, 2))
            raise RoutineError("GOOGLE_WRITE_FAILED") from None
        self.refresh()

    def verify_values(self, target, rows):
        return self.snapshot(target) == rectangle(rows, target.height, target.width)

