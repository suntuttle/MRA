from .diagnostics import context, failure
"""Daily revenue postprocessing using verified, previously collected exports."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re

from openpyxl import load_workbook

from .core import RoutineError, Source, atomic_json, cell_value, file_hash, is_identifier, serial
from .runner import SEOUL, day_matches, digest
from .sheets import GoogleSheetsRepository, Target, rectangle
from .runtime import user_root


def number(value):
    try:
        value = Decimal(str(value or 0).strip().replace(",", "").replace("₩", "").replace("원", ""))
        if not value.is_finite():
            raise ValueError()
        return value
    except (ValueError, InvalidOperation):
        raise RoutineError("REVENUE_NUMBER_INVALID") from None


def as_day(value, target):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (float, int)) and not isinstance(value, bool):
        return date(1899, 12, 30) + timedelta(days=int(value))
    if isinstance(value, str):
        value = value.strip()
        for pattern in ("%Y-%m-%d", "%Y.%m.%d", "%Y/%m/%d"):
            try:
                return datetime.strptime(value[:10].replace(" ", ""), pattern).date()
            except ValueError:
                pass
    return None


def comparable_orders(rows):
    result = []
    for row in rectangle(rows, len(rows), 16):
        values = []
        for column, value in enumerate(row):
            if column == 0 and isinstance(value, str):
                try:
                    value = serial(datetime.fromisoformat(value.strip()))
                except ValueError:
                    pass
            if column == 0 and isinstance(value, (int, float)):
                value = round(value, 8)
            elif isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]*", value):
                value = int(value)
            values.append(value)
        result.append(values)
    return result


@dataclass
class CollectedFile:
    source: Source
    path: Path | None
    run_dir: Path

    def evidence(self):
        return {"source_key": self.source.key, "run_dir": str(self.run_dir),
                "path": str(self.path) if self.path else None,
                "sha256": file_hash(self.path) if self.path else None,
                "confirmed_empty": self.path is None}


def find_collected(root, preferred, kind, target, account=""):
    """Use the collection index, never a filename-only search."""
    folders = [preferred]
    runs = root / "data" / "runs"
    if runs.exists():
        folders.extend(sorted((p for p in runs.iterdir() if p.is_dir() and p != preferred),
                              key=lambda p: p.stat().st_mtime_ns, reverse=True))
    for folder in folders:
        try:
            inputs = json.loads((folder / "inputs.json").read_text(encoding="utf-8-sig"))
            collection = json.loads((folder / "collection.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        candidates = []
        for key in set(inputs.get("files", {})) | set(inputs.get("empty_sources", [])):
            parts = key.split(":")
            if parts[0] != kind or (parts[1] if len(parts) == 3 else "") != account:
                continue
            try:
                dates = parts[-1].split("~")
                start, end = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
            except ValueError:
                continue
            if not start <= target <= end:
                continue
            source = Source(kind, start, account, end)
            state = collection.get("status", {}).get(key)
            if collection.get("errors", {}).get(key):
                continue
            if state == "EMPTY" and key in inputs.get("empty_sources", []) and kind in {"orders", "fulfillment"}:
                candidates.append(CollectedFile(source, None, folder))
            elif state == "VALIDATED" and key in inputs.get("files", {}):
                relative = inputs["files"][key]
                if collection.get("files", {}).get(key) != relative:
                    continue
                path = (folder / relative).resolve()
                if not path.is_relative_to((folder / source.folder).resolve()) or not path.is_file():
                    raise RoutineError("REVENUE_SOURCE_INVALID")
                candidates.append(CollectedFile(source, path, folder))
        if len(candidates) > 1:
            exact = [item for item in candidates if item.source.query_date == item.source.end_date == target]
            if len(exact) == 1:
                return exact[0]
            raise RoutineError("REVENUE_SOURCE_AMBIGUOUS")
        if candidates:
            return candidates[0]
    raise RoutineError("REVENUE_SOURCE_MISSING")


def read_orders(item, target, fulfillment=False):
    if item.path is None:
        return [], (), 0, item.evidence()
    before = file_hash(item.path)
    workbook = load_workbook(item.path, read_only=True, data_only=True)
    try:
        if len(workbook.sheetnames) != 1:
            raise RoutineError("REVENUE_ORDER_SCHEMA")
        iterator = workbook.active.iter_rows()
        first = next(iterator, ())
        headers = tuple(str(c.value or "").strip() for c in first[:16])
        if len(headers) != 16 or headers[0] != "결제완료일" or headers.count("쇼핑몰") != 1:
            raise RoutineError("REVENUE_ORDER_SCHEMA")
        rows, changed = [], 0
        shop = headers.index("쇼핑몰")
        total = 0
        for cells in iterator:
            if not any(c.value is not None and c.value != "" for c in cells):
                continue
            total += 1
            day = as_day(cells[0].value, target)
            if day is None or not item.source.query_date <= day <= item.source.end_date:
                raise RoutineError("REVENUE_SOURCE_DATE_MISMATCH")
            if day != target:
                continue
            values = [cell_value(c, is_identifier(headers[i])) for i, c in enumerate(cells[:16])]
            values += [None] * (16 - len(values))
            if fulfillment:
                if values[shop] != "스마트스토어":
                    raise RoutineError("REVENUE_FULFILLMENT_ACCOUNT")
                values[shop] = "도착보장"
                changed += 1
            rows.append(values)
    finally:
        workbook.close()
    if file_hash(item.path) != before:
        raise RoutineError("SOURCE_CHANGED")
    return rows, headers, changed, {**item.evidence(), "file_rows": total, "target_rows": len(rows)}


def rocket_totals(item, target):
    if item.path is None:
        raise RoutineError("REVENUE_SOURCE_INVALID")
    before = file_hash(item.path)
    workbook = load_workbook(item.path, read_only=True, data_only=True)
    try:
        if "vendor item metrics" not in workbook.sheetnames:
            raise RoutineError("REVENUE_SALES_SCHEMA")
        iterator = workbook["vendor item metrics"].iter_rows(values_only=True)
        headers = tuple(str(v or "").strip() for v in next(iterator, ()))
        names = ("옵션 ID", "판매방식", "매출(원)", "판매량")
        if any(headers.count(name) != 1 for name in names):
            raise RoutineError("REVENUE_SALES_SCHEMA")
        index = {name: headers.index(name) for name in names}
        date_headers = [name for name in ("날짜", "판매일", "판매일자", "일자") if name in headers]
        if not date_headers and not item.source.query_date == item.source.end_date == target:
            raise RoutineError("REVENUE_SOURCE_DATE_MISMATCH")
        sales, quantity, count = Decimal(0), Decimal(0), 0
        seen = set()
        for row in iterator:
            if not any(v is not None and v != "" for v in row):
                continue
            if date_headers and as_day(row[headers.index(date_headers[0])], target) != target:
                continue
            identifier = str(row[index["옵션 ID"]] or "").strip().lstrip("'")
            if identifier in {"합계", "총합계", "전체 합계", "소계", "Total"}:
                continue
            channel = str(row[index["판매방식"]] or "").strip()
            if not identifier:
                raise RoutineError("REVENUE_SALES_SCHEMA")
            if channel != "로켓그로스":
                if channel not in {"판매자배송", "CGF", "로켓직구", "로켓배송"}:
                    raise RoutineError("REVENUE_SALES_CHANNEL")
                continue
            if identifier in seen:
                raise RoutineError("REVENUE_SALES_DUPLICATE")
            seen.add(identifier)
            sales += number(row[index["매출(원)"]])
            quantity += number(row[index["판매량"]])
            count += 1
        if quantity != quantity.to_integral_value() or sales != sales.to_integral_value():
            raise RoutineError("REVENUE_NUMBER_INVALID")
    finally:
        workbook.close()
    if before != file_hash(item.path):
        raise RoutineError("SOURCE_CHANGED")
    return {"sales": int(sales), "quantity": int(quantity), "option_rows": count,
            "evidence": item.evidence()}


class RevenueRunner:
    def __init__(self, repo, state, run_dir, target, dry_run, record):
        self.repo, self.state, self.run_dir = repo, state, run_dir
        self.target, self.dry_run, self.record = target, dry_run, record
        self.order_sheet = f"플토 {target:%Y%m}"
        self.daily_sheet = f"★일매출★{target:%y}년{target.month}월"
        self.planned_rows = {}

    def verify(self, target, rows, append):
        if append:
            return comparable_orders(self.repo.snapshot(target)) == comparable_orders(
                rectangle(rows, target.height, target.width))
        return self.repo.verify_values(target, rows)

    def task(self, name, action):
        key = f"revenue-{name}:{self.target}"
        self.record(key, "PROCESSING")
        try:
            with context(작업=key):
                return action(key)
        except Exception as error:
            code = str(error) if isinstance(error, RoutineError) else "REVENUE_INPUT_INVALID"
            failure(code, error, 작업=key)
            self.record(key, "FAILED", error_code=code)
            return None

    def write(self, key, rows, evidence, *, append=False, cell=None, adopted=None):
        status, previous = self.state.get(self.repo.id, key)
        payload = digest(comparable_orders(rows) if append else rows)
        details = {"payload": payload, "row_count": len(rows), "evidence": evidence,
                   "target_date": self.target.isoformat()}
        # A completed legacy XYZ entry must not cause the new AB:AD destination
        # to be skipped. Pending writes retain their old recovery contract.
        if status == "SUCCESS" and not append and cell is not None and previous.get("target"):
            old = Target(**previous["target"])
            if old != cell:
                known_move = (old.sheet == cell.sheet and old.row == cell.row
                              and old.col == 24 and cell.col == 28
                              and old.height == cell.height == 1 and old.width == cell.width == 3
                              and key == f"revenue-daily:{self.target}")
                if not known_move or previous.get("payload") != payload:
                    raise RoutineError("REVENUE_EXISTING_CONFLICT")
                details["relocated_from"] = old.a1
                status, previous = None, {}
        if self.state.has_other_pending_write(self.repo.id, key, self.order_sheet if append else self.daily_sheet):
            raise RoutineError("EARLIER_SHEET_WRITE_PENDING")
        if status in {"SUCCESS", "WRITE_PENDING"}:
            if previous["payload"] != payload:
                raise RoutineError("REVENUE_EXISTING_CONFLICT")
            if not rows:
                self.record(key, "SKIPPED_DUPLICATE", **previous)
                return True
            target = Target(**previous["target"])
            if not append and cell is not None and target != cell:
                raise RoutineError("REVENUE_TARGET_CHANGED_PENDING" if status == "WRITE_PENDING"
                                   else "REVENUE_EXISTING_CONFLICT")
            if target.sheet != (self.order_sheet if append else self.daily_sheet):
                raise RoutineError("REVENUE_EXISTING_CONFLICT")
            if self.verify(target, rows, append):
                if status == "WRITE_PENDING" and not self.dry_run:
                    self.state.save(self.repo.id, key, "SUCCESS", previous)
                self.record(key, "SKIPPED_DUPLICATE" if status == "SUCCESS" else "SUCCESS", **previous)
                return True
            if status == "SUCCESS":
                raise RoutineError("REVENUE_EXISTING_CONFLICT")
            details = previous
        elif not rows:
            if not self.dry_run:
                self.state.save(self.repo.id, key, "SUCCESS", details)
            self.record(key, "EMPTY", **details)
            return True
        else:
            if append:
                used = self.repo.used(self.order_sheet, 2, 2, 1)
                row = max(len(used) + 2, self.planned_rows.get(self.order_sheet, 2))
                target = adopted or Target(self.order_sheet, row, 2, len(rows), 16)
            else:
                target = cell
            details.update(target=vars(target), written_range=target.a1)
        snapshot = self.repo.snapshot(target, formulas=True)
        if status == "WRITE_PENDING" and digest(snapshot) != details["before"]:
            raise RoutineError("REVENUE_EXISTING_CONFLICT")
        if status != "WRITE_PENDING" and self.verify(target, rows, append):
            details["existing_verified"] = True
            if not self.dry_run:
                self.state.save(self.repo.id, key, "SUCCESS", details)
            self.record(key, "SKIPPED_DUPLICATE", **details)
            return True
        if any(isinstance(v, str) and v.startswith("=") for row in snapshot for v in row):
            raise RoutineError("TARGET_FORMULA_PRESENT")
        if status != "WRITE_PENDING" and any(v is not None for row in snapshot for v in row):
            if self.verify(target, rows, append):
                if not self.dry_run:
                    self.state.save(self.repo.id, key, "SUCCESS", details)
                self.record(key, "SKIPPED_DUPLICATE", **details)
                return True
            # B:M identifies the order. Monthly templates can retain old shipping
            # cells in N:Q while all order fields are blank. Back up those cells.
            if not append or any(v is not None for row in snapshot for v in row[:12]):
                raise RoutineError("REVENUE_EXISTING_CONFLICT")
            details["replaced_unkeyed_cells"] = sum(v is not None for row in snapshot for v in row)
        if self.dry_run:
            if append:
                self.planned_rows[self.order_sheet] = target.row + target.height
            self.record(key, "PLANNED", **details)
            return True
        backup = self.run_dir / "revenue-backups"
        backup.mkdir(parents=True, exist_ok=True)
        filename = hashlib.sha256((self.repo.id + key + target.a1 + payload).encode()).hexdigest() + ".json"
        if not (backup / filename).exists():
            atomic_json(backup / filename, {"range": target.a1, "values": snapshot})
        details["before"] = digest(snapshot)
        self.state.save(self.repo.id, key, "WRITE_PENDING", details)
        self.repo.write_values(target, rectangle(rows, target.height, target.width))
        if not self.verify(target, rows, append):
            raise RoutineError("WRITE_VERIFY_FAILED")
        self.state.save(self.repo.id, key, "SUCCESS", details)
        self.record(key, "SUCCESS", **details)
        return True

    def daily_row(self):
        props = self.repo.grid(self.daily_sheet)
        values = self.repo.read_range(Target(self.daily_sheet, 1, 1,
                                           props["gridProperties"]["rowCount"], 1).a1)
        matches = [index for index, row in enumerate(values, 1)
                   if index > props["gridProperties"].get("frozenRowCount", 0)
                   and row and as_day(row[0], self.target) == self.target]
        if len(matches) != 1:
            raise RoutineError("REVENUE_DATE_ROW_UNVERIFIED")
        return matches[0]

    def run(self, settings, root, preferred):
        results, loaded = {}, {}
        for kind, account in (("orders", ""), ("fulfillment", ""), ("sales", "BOMNAL"), ("sales", "MITCHU")):
            name = kind if not account else account.lower()
            def load(key, kind=kind, account=account, name=name):
                item = find_collected(root, preferred, kind, self.target, account)
                result = rocket_totals(item, self.target) if account else read_orders(item, self.target, kind == "fulfillment")
                loaded[name] = result
                self.record(key, "VALIDATED", **(result if account else {
                    "row_count": len(result[0]), "changed_accounts": result[2], "evidence": result[3]}))
                return True
            results[name] = self.task(f"file-{name}", load)
        if not self.repo:
            raise RoutineError("REVENUE_DESTINATION_REQUIRED")
        self.repo.grid(self.order_sheet)
        if self.daily_sheet not in self.repo.grids:
            self.daily_sheet = f"★일매출★{self.target:%y}년{self.target:%m}월"
        self.repo.grid(self.daily_sheet)
        if results["orders"]:
            orders, headers, _, evidence = loaded["orders"]
            delivery, delivery_headers, changed, delivery_evidence = loaded.get("fulfillment", ([], (), 0, {}))
            if delivery_headers and headers and headers != delivery_headers:
                raise RoutineError("REVENUE_ORDER_SCHEMA")
            expected_headers = headers or delivery_headers
            actual_headers = self.repo.read_range(Target(self.order_sheet, 1, 2, 6, 16).a1)
            def matching_header(row):
                values = tuple(str(v or "").strip().replace("배송메시지", "배송메세지")
                               for v in rectangle([row], 1, 16)[0])
                expected = tuple(value.replace("배송메시지", "배송메세지") for value in expected_headers)
                return (values == expected or
                        values[:15] == expected[:15] and values[15] == ""
                        and bool(expected[15]))
            if expected_headers and not any(matching_header(row) for row in actual_headers):
                raise RoutineError("REVENUE_TARGET_HEADERS_UNVERIFIED")
            # Identify manually entered daily rows before claiming an existing range.
            existing = self.repo.used(self.order_sheet, 2, 2, 16)
            matches = [(index, row) for index, row in enumerate(existing, 2)
                       if row and as_day(row[0], self.target) == self.target]
            untracked = not any(self.state.get(self.repo.id, f"revenue-{name}:{self.target}")[0]
                                for name in ("orders", "fulfillment"))
            covered = sum(self.state.get(self.repo.id, f"revenue-{name}:{self.target}")[1].get("row_count", 0)
                          for name in ("orders", "fulfillment"))
            adopted = {}
            if matches:
                actual = rectangle([row for _, row in matches], len(matches), 16)
                combined = orders + delivery
                exact = (comparable_orders(actual) == comparable_orders(combined) and [r for r, _ in matches]
                         == list(range(matches[0][0], matches[0][0] + len(matches))))
                if untracked and not exact:
                    raise RoutineError("REVENUE_EXISTING_CONFLICT")
                if not untracked and not exact and len(matches) > covered:
                    raise RoutineError("REVENUE_EXISTING_CONFLICT")
                if exact and orders:
                    adopted["orders"] = Target(self.order_sheet, matches[0][0], 2, len(orders), 16)
                if exact and delivery:
                    adopted["fulfillment"] = Target(self.order_sheet, matches[0][0] + len(orders), 2, len(delivery), 16)
            results["orders-write"] = self.task("orders", lambda key: self.write(
                key, orders, evidence, append=True, adopted=adopted.get("orders")))
            if results["orders-write"] and results["fulfillment"]:
                results["fulfillment-write"] = self.task("fulfillment", lambda key: self.write(
                    key, delivery, {**delivery_evidence, "changed_accounts": changed},
                    append=True, adopted=adopted.get("fulfillment")))
        if results["bomnal"] and results["mitchu"]:
            spring, mitchu = loaded["bomnal"], loaded["mitchu"]
            row = self.daily_row()
            results["daily-write"] = self.task("daily", lambda key: self.write(
                key, [[spring["sales"], mitchu["sales"], spring["quantity"] + mitchu["quantity"]]],
                {"BOMNAL": spring, "MITCHU": mitchu, "combined_sales": spring["sales"] + mitchu["sales"]},
                cell=Target(self.daily_sheet, row, 28, 1, 3)))
            def formula_check(key):
                formulas = self.repo.read_range(Target(self.daily_sheet, row, 16, 1, 1).a1, formulas=True)
                if not formulas or not isinstance(formulas[0][0], str) or not formulas[0][0].startswith("="):
                    raise RoutineError("REVENUE_DELIVERY_FORMULA_UNVERIFIED")
                formula = formulas[0][0]
                if "도착보장" not in formula:
                    source = re.escape("'" + self.order_sheet + "'!")
                    expected = (rf"=SUMIFS\({source}\$I:\$I,{source}\$A:\$A,\$A{row},"
                                rf"{source}\$C:\$C,\$?P\$13\)")
                    if not re.fullmatch(expected, re.sub(r"\s+", "", formula), re.I):
                        # Sheet names contain meaningful spaces, so keep those in the comparison.
                        if not re.fullmatch(expected, formula, re.I):
                            raise RoutineError("REVENUE_DELIVERY_FORMULA_UNVERIFIED")
                    criterion = self.repo.read_range(Target(self.daily_sheet, 13, 16, 1, 1).a1)
                    if criterion != [["도착보장"]]:
                        raise RoutineError("REVENUE_DELIVERY_FORMULA_UNVERIFIED")
                self.record(key, "VALIDATED", written_range=Target(self.daily_sheet, row, 16, 1, 1).a1)
                return True
            results["delivery-formula"] = self.task("delivery-formula", formula_check)
        self.record(f"revenue-trial:{self.target}", "RULES_PENDING",
                    error_code="REVENUE_TRIAL_RULES_PENDING")
        return all(results.values()) and all(results.get(k) for k in (
            "orders-write", "fulfillment-write", "daily-write", "delivery-formula"))


def execute_revenue(settings, config_path, state, preferred, run_date, targets, dry_run, record):
    """Postprocess independently of the normal inventory/sales destination."""
    destination = settings.get("revenue", {}).get("spreadsheets", {})
    default = settings.get("google", {}).get("future_sales_management_spreadsheet_id", "")
    for target in targets:
        key = f"revenue:{target}"
        with context(작업=key, 집계일=target.isoformat(), 단계="매출관리 집계·시트 반영"):
            record(key, "PROCESSING")
            record(f"revenue-trial:{target}", "RULES_PENDING", error_code="REVENUE_TRIAL_RULES_PENDING")
            try:
                document = destination.get(str(target.year), default)
                credential = settings.get("google", {}).get("credentials_path", "")
                credential = Path(credential)
                if not credential.is_absolute():
                    credential = config_path.parent / credential
                repo = GoogleSheetsRepository.connect(document, str(credential)) if document else None
                if repo and str(target.year) not in destination:
                    if str(target.year) not in repo.title:
                        raise RoutineError("REVENUE_DOCUMENT_YEAR_UNVERIFIED")
                runner = RevenueRunner(repo, state, preferred, target, dry_run, record)
                ok = runner.run(settings, user_root(), preferred)
                record(key, "PLANNED" if ok and dry_run else "SUCCESS" if ok else "BLOCKED",
                       target_date=target.isoformat(), document=document,
                       completed_at=datetime.now(SEOUL).isoformat())
            except Exception as error:
                failure(str(error) if isinstance(error, RoutineError) else "REVENUE_INPUT_INVALID", error, 작업=key)
                record(key, "FAILED", error_code=str(error) if isinstance(error, RoutineError) else "REVENUE_INPUT_INVALID")
