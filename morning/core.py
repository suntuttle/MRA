from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
import hashlib
import json
import re
import time
from tempfile import NamedTemporaryFile
from itertools import chain

from openpyxl import load_workbook


class RoutineError(Exception):
    pass


ALIASES = {"BOMNAL": "봄날", "MITCHU": "믿추"}
FILTER_HEADERS = {
    "inventory": "판매가능재고 (실시간 기준)",
    "sales": "판매량",
}
PREFIXES = {
    "office": "재고관리_",
    "orders": "매출관리_",
    "fulfillment": "매출관리_",
    "inventory": "inventory_health_sku_info_",
    "sales": "SELLER_INSIGHTS_VENDOR_ITEM_METRICS_",
}
SHEETS = {
    "office": "🍀사무실재고", "inventory": "재고", "sales": "판매",
    "fulfillment": "N판매", "timestamp": "❤️메인❤️",
}


@dataclass(frozen=True)
class BusinessCalendar:
    holidays: frozenset[date] = frozenset()
    weekend_is_non_business_day: bool = True

    def sales_dates(self, today):
        end = today - timedelta(days=1)
        start = end
        while start in self.holidays or (
            self.weekend_is_non_business_day and start.weekday() >= 5
        ):
            start -= timedelta(days=1)
        return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


@dataclass(frozen=True)
class Source:
    kind: str
    query_date: date
    account: str = ""
    query_end: date | None = None

    @property
    def end_date(self):
        return self.query_end or self.query_date

    @property
    def key(self):
        day = self.query_date.isoformat()
        if self.end_date != self.query_date:
            day += "~" + self.end_date.isoformat()
        return ":".join(part for part in (self.kind, self.account, day) if part)

    @property
    def folder(self):
        if self.account:
            return Path("coupang", self.account.lower(), self.kind)
        return Path("playauto", {"office": "inventory", "orders": "total_orders"}.get(self.kind, self.kind))


def expected_sources(today, calendar, legacy_playauto=False):
    yesterday = today - timedelta(days=1)
    playauto_days = ([yesterday - timedelta(days=offset) for offset in (2, 1, 0)]
                     if today.weekday() == 0 else [yesterday])
    return [
        *(Source(kind, day, query_end=None if legacy_playauto else yesterday)
          for day in (playauto_days if legacy_playauto else playauto_days[:1])
          for kind in ("orders", "fulfillment")),
        Source("office", today),
        *(Source("inventory", today, account) for account in ALIASES),
        *(Source("sales", day, account) for account in ALIASES for day in calendar.sales_dates(today)),
    ]


def present(value):
    return value is not None and value != ""


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def serial(value):
    if not isinstance(value, datetime):
        value = datetime.combine(value, datetime.min.time())
    return (value.replace(tzinfo=None) - datetime(1899, 12, 30)).total_seconds() / 86400


def numeric_value(value):
    """Convert plain decimal text only; formulas, units and percentages stay intact."""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("'"):
            text = text[1:]
        if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", text):
            number = float(text) if "." in text else int(text)
            if -float("inf") < number < float("inf"):
                return number
    return value


def is_identifier(label):
    return isinstance(label, str) and bool(re.search(
        r"ID$|코드$|주문번호$", re.sub(r"\s+", "", label), re.IGNORECASE))


def clean_identifier(value):
    return value.strip().lstrip("'‘’＇").lstrip() if isinstance(value, str) else value


def cell_value(cell, identifier):
    value = cell.value
    if not present(value):
        return None
    if identifier:
        if isinstance(value, int) and re.fullmatch(r"0+", getattr(cell, "number_format", "") or ""):
            return str(value).zfill(len(cell.number_format))
        return clean_identifier(str(value))
    if isinstance(value, date):
        return serial(value)
    if isinstance(value, (str, int, float, bool)):
        return value
    raise RoutineError("EXCEL_SCHEMA_CHANGED")


@dataclass
class Parsed:
    rows: list
    source_count: int
    width: int
    headers: tuple


def read_export(path, source):
    if path.suffix.lower() != ".xlsx" or not path.name.startswith(PREFIXES[source.kind]):
        raise RoutineError("DOWNLOAD_INVALID")
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception:
        raise RoutineError("DOWNLOAD_INVALID") from None
    try:
        name = {"inventory": "Excel Data", "sales": "vendor item metrics"}.get(source.kind)
        if name and name not in workbook.sheetnames:
            raise RoutineError("EXCEL_SCHEMA_CHANGED")
        if not name and len(workbook.sheetnames) != 1:
            raise RoutineError("EXCEL_SCHEMA_CHANGED")
        return parse_rows(workbook[name or workbook.sheetnames[0]].iter_rows(), source)
    finally:
        workbook.close()


def parse_rows(rows, source):
    header_name = FILTER_HEADERS.get(source.kind)
    expected_first = "SKU코드" if source.kind == "office" else "결제완료일"
    for index, row in enumerate(rows):
        headers = [cell.value.strip() if isinstance(cell.value, str) else cell.value for cell in row]
        if not header_name or header_name in headers:
            break
        if index == 19:
            raise RoutineError("REQUIRED_HEADER_MISSING")
    else:
        raise RoutineError("REQUIRED_HEADER_MISSING")

    if header_name:
        if headers.count(header_name) != 1:
            raise RoutineError("EXCEL_SCHEMA_CHANGED")
        filter_column = headers.index(header_name)
    elif not headers or headers[0] != expected_first:
        raise RoutineError("REQUIRED_HEADER_MISSING")
    width = 3 if source.kind == "office" else max(i + 1 for i, value in enumerate(headers) if present(value))
    subheaders = ()
    if source.kind == "inventory":
        next_row = next(rows, ())
        values = tuple(cell.value for cell in next_row)
        # The export groups recent sales and inventory age over a second header row.
        if (len(values) > 13 and values[:10] == (None,) * 10
                and values[10:14] == ("지난 7일", "지난 30일", "지난 7일", "지난 30일")):
            subheaders = values
        elif next_row:
            rows = chain((next_row,), rows)
    identifiers = {
        i for i, label in enumerate(headers) if is_identifier(label)
    }
    payload = []
    source_count = 0
    last_sku = 0
    for row in rows:
        if not any(present(cell.value) for cell in row):
            if source.kind == "office":
                payload.append([None] * 3)
            continue
        if source.kind != "office":
            width = max(width, max(i + 1 for i, cell in enumerate(row) if present(cell.value)))
        if header_name:
            quantity = row[filter_column].value
            try:
                numeric = float(str(quantity).strip())
            except (TypeError, ValueError):
                # The inventory export has a second header line above its first data row.
                if source.kind == "inventory" and source_count == 0 and index == 0 and isinstance(quantity, str) and quantity == header_name:
                    index += 1
                    continue
                raise RoutineError("EXCEL_SCHEMA_CHANGED") from None
            if not (-float("inf") < numeric < float("inf")):
                raise RoutineError("EXCEL_SCHEMA_CHANGED")
            source_count += 1
            if numeric == 0:
                continue
        else:
            source_count += 1
        values = [cell_value(cell, i in identifiers) for i, cell in enumerate(row[:width])]
        if source.kind == "inventory":
            # The inventory sheet stores ordinary IDs as numbers. Keep padded and
            # longer IDs exact, with no embedded apostrophe in the cell value.
            for i in identifiers.intersection(range(1, min(4, len(values)))):
                value = values[i]
                if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,14}", value):
                    values[i] = int(value)
        # Both exports begin in column C after the account/date prefix.
        bounds = {"inventory": (7, 29), "sales": (6, 18)}.get(source.kind)
        if bounds:
            for i in range(bounds[0], min(bounds[1] + 1, len(values))):
                if i not in identifiers:
                    values[i] = numeric_value(values[i])
        if source.kind in {"orders", "fulfillment"}:
            raw_day = row[0].value
            day = raw_day.date() if isinstance(raw_day, datetime) else raw_day
            if isinstance(day, str):
                day = day.strip()[:10].replace(".", "-").replace("/", "-")
            if isinstance(day, str):
                try:
                    day = date.fromisoformat(day)
                except ValueError:
                    raise RoutineError("SOURCE_DATE_MISMATCH") from None
            if not isinstance(day, date) or not source.query_date <= day <= source.end_date:
                raise RoutineError("SOURCE_DATE_MISMATCH")
        payload.append(values)
        if source.kind == "office" and present(values[0]):
            last_sku = len(payload)
    if source.kind == "office":
        payload = payload[:last_sku]
    if not source_count or (source.kind == "office" and not payload):
        raise RoutineError("EMPTY_SOURCE_REVIEW")
    payload = [(row + [None] * width)[:width] for row in payload]
    return Parsed(payload, source_count, width, (tuple(headers[:width]), subheaders[:width]))


class TotalOrderProcessor:
    def inspect(self, path, source):
        parsed = read_export(path, source)
        return {"source_count": parsed.source_count, "columns": parsed.width, "sha256": file_hash(path)}


def atomic_json(path, value):
    # Each writer owns a unique temporary file. Close it before Windows replacement.
    path = Path(path)
    temp = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            temp = Path(stream.name)
            json.dump(value, stream, ensure_ascii=False, indent=2)
        for attempt in range(6):
            try:
                temp.replace(path)
                return
            except OSError as error:
                transient = isinstance(error, PermissionError) or getattr(error, "winerror", None) in {5, 32, 33}
                if not transient or attempt == 5:
                    raise
                time.sleep(0.05 * 2 ** attempt)
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass

