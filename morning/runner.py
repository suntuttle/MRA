from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from .core import ALIASES, Source, RoutineError, TotalOrderProcessor, atomic_json, file_hash, read_export, serial
from .sheets import Target, rectangle
from .diagnostics import event, failure, context


SEOUL = ZoneInfo("Asia/Seoul")


def digest(rows):
    # Sheets may return an integral number as either an int or a float.
    normalized = [
        [int(v) if isinstance(v, float) and v.is_integer() else v for v in row]
        for row in rows
    ]
    return hashlib.sha256(json.dumps(normalized, ensure_ascii=False).encode()).hexdigest()


def day_matches(value, query_day):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value) == int(serial(query_day))
    return isinstance(value, str) and value.strip()[:10] == query_day.isoformat()


class Runner:
    def __init__(self, run_dir, today, state, repo, sheets, *, dry_run, confirm_inventory, force_test=False):
        self.run_dir = run_dir
        self.today = today
        self.state = state
        self.repo = repo
        self.sheets = sheets
        self.dry_run = dry_run
        self.confirm_inventory = confirm_inventory
        self.force_test = force_test
        self.next_planned_row = {}
        self.report = {"run_date": today.isoformat(), "dry_run": dry_run,
                       "force_test": force_test, "tasks": {}}

    def record(self, key, status, **details):
        self.report["tasks"][key] = {"status": status, **details}
        event("작업 결과", 작업=key, 상태=status, 오류코드=details.get("error_code"), 반영범위=details.get("written_range"))
        if status in {"FAILED", "BLOCKED", "NEEDS_CONFIRMATION"}:
            failure(details.get("error_code") or "DEPENDENCY_BLOCKED", 작업=key)
        atomic_json(self.run_dir / ("dry-run.json" if self.dry_run else "manifest.json"), self.report)

    def step(self, key, action):
        self.record(key, "PROCESSING")
        try:
            with context(작업=key, 단계="시트 처리"):
                return action()
        except RoutineError as error:
            code = str(error)
            failure(code, error, 작업=key)
            self.record(key, "NEEDS_CONFIRMATION" if code == "MANUAL_CONFIRM_REQUIRED" else "FAILED", error_code=code)
            if not self.dry_run:
                status, previous = self.state.get(self.repo.id, key)
                if status != "SUCCESS":
                    self.state.save(self.repo.id, key, status or "FAILED", {**previous, "error_code": code})
            return False

    def blocked(self, key, error_code=None):
        details = {"error_code": error_code} if error_code else {}
        self.record(key, "BLOCKED", **details)
        if not self.dry_run:
            status, _ = self.state.get(self.repo.id, key)
            if status not in {"SUCCESS", "WRITE_PENDING"}:
                self.state.save(self.repo.id, key, "BLOCKED", details)
        return False

    def execute(self, sources, inputs, require_orders, source_errors=None, empty_sources=()):
        inventories = {}
        ready = []
        sales_ready = []
        orders_results = []
        for source in sources:
            def process():
                if source.key in empty_sources:
                    if source.kind not in {"orders", "fulfillment"}:
                        raise RoutineError("EMPTY_SOURCE_REVIEW")
                    if source.kind == "fulfillment":
                        return self.publish_fulfillment(source, [], {"empty_result": True}, 16)
                    self.record(source.key, "EMPTY", row_count=0)
                    return True
                relative = inputs.get(source.key)
                if not isinstance(relative, str):
                    if source_errors and source_errors.get(source.key):
                        return self.blocked(source.key, source_errors[source.key])
                    raise RoutineError("SOURCE_MISSING")
                path = (self.run_dir / relative).resolve()
                folder = self.run_dir / source.folder
                if not path.is_relative_to(folder) or not path.is_file():
                    raise RoutineError("SOURCE_MISSING")
                if source.kind == "orders":
                    metrics = TotalOrderProcessor().inspect(path, source)
                    self.record(source.key, "COLLECTED_FOR_V2", input_file=path.name, **metrics)
                    return True
                sha = file_hash(path)
                parsed = read_export(path, source)
                if file_hash(path) != sha:
                    raise RoutineError("SOURCE_CHANGED")
                info = {"input_file": path.name, "sha256": sha, "source_count": parsed.source_count}
                if source.kind == "inventory":
                    inventories[source.account] = (parsed, info)
                    self.record(source.key, "VALIDATED", row_count=len(parsed.rows), **info)
                    return True
                rows = parsed.rows
                if source.kind == "fulfillment":
                    return self.publish_fulfillment(source, rows, info, parsed.width)
                if source.kind == "sales":
                    rows = [[ALIASES[source.account], serial(source.query_date), *row] for row in rows]
                if self.force_test and source.kind in {"sales", "fulfillment"}:
                    return self.replace_day(source, rows, info, parsed.width + (2 if source.kind == "sales" else 0))
                return self.publish(source.key, source.kind, rows, info, source=source)

            succeeded = self.step(source.key, process)
            if source.kind == "orders":
                orders_results.append(succeeded)
            else:
                ready.append(succeeded)
                if source.kind == "sales":
                    sales_ready.append(succeeded)

        inventory_key = f"inventory-replace:{self.today}"
        if set(inventories) != set(ALIASES):
            ready.append(self.blocked(inventory_key, "INCOMPLETE_INVENTORY"))
        else:
            inventory_ready = self.step(inventory_key, lambda: self.replace_inventory(inventory_key, inventories))
            ready.append(inventory_ready)
            if inventory_ready:
                ready.append(self.step(f"inventory-updated:{self.today}", lambda: self.updated("inventory")))
        if sales_ready and all(sales_ready):
            ready.append(self.step(f"sales-updated:{self.today}", lambda: self.updated("sales")))
        timestamp_key = f"timestamp:{self.today}"
        orders_ready = bool(orders_results) and all(orders_results)
        if all(ready) and (orders_ready or not require_orders):
            ready.append(self.step(timestamp_key, self.timestamp))
        else:
            self.blocked(timestamp_key)
        return all(ready) and orders_ready

    def publish_fulfillment(self, source, rows, info, width):
        results = []
        for offset in range((source.end_date - source.query_date).days + 1):
            day = source.query_date + timedelta(days=offset)
            daily = Source("fulfillment", day)
            daily_rows = [row for row in rows if day_matches(row[0], day)]
            if self.force_test:
                result = self.replace_day(daily, daily_rows, info, width)
            else:
                existing = [row for row in self.repo.used(self.sheets["fulfillment"], 2, 2, width)
                            if row and day_matches(row[0], day)]
                if daily_rows and len(existing) == len(daily_rows) and (
                        sorted(digest([row]) for row in rectangle(existing, len(existing), width))
                        == sorted(digest([row]) for row in rectangle(daily_rows, len(daily_rows), width))):
                    self.record(daily.key, "SKIPPED_DUPLICATE", row_count=len(daily_rows))
                    results.append(True)
                    continue
                if not daily_rows and existing:
                    raise RoutineError("EXISTING_DATE_REVIEW_REQUIRED")
                result = self.publish(daily.key, "fulfillment", daily_rows, info, source=daily)
                if not daily_rows:
                    self.record(daily.key, "EMPTY", row_count=0)
            results.append(result)
        if source.end_date != source.query_date:
            self.record(source.key, "SUCCESS" if not self.dry_run else "PLANNED",
                        row_count=len(rows), grouped_dates=True)
        return all(results)

    def replace_inventory(self, key, inventories):
        if set(inventories) != set(ALIASES):
            raise RoutineError("INCOMPLETE_INVENTORY")
        if len({(parsed.width, parsed.headers) for parsed, _ in inventories.values()}) != 1:
            raise RoutineError("INVENTORY_SCHEMA_MISMATCH")
        rows = [
            [ALIASES[account], *row]
            for account in ALIASES for row in inventories[account][0].rows
        ]
        info = {"accounts": {account: {**details, "rows": len(parsed.rows)}
                             for account, (parsed, details) in inventories.items()}}
        return self.publish(key, "inventory", rows, info)

    def timestamp(self):
        key = f"timestamp:{self.today}"
        previous = self.reusable_state(key)[1]
        value = previous.get("timestamp", serial(datetime.now(SEOUL).replace(microsecond=0)))
        return self.publish(key, "timestamp", [[value]], {"timestamp": value})

    def updated(self, kind):
        key = f"{kind}-updated:{self.today}"
        previous = self.reusable_state(key)[1]
        now = datetime.now(SEOUL)
        if kind == "inventory":
            value = previous.get("timestamp", serial(now.replace(microsecond=0)))
            if isinstance(value, str):
                year, month, day, period, clock = value.split()
                wall = datetime.strptime(f"{year} {month} {day} {clock}", "%Y. %m. %d %H:%M:%S")
                value = serial(wall.replace(hour=wall.hour % 12 + (12 if period == "오후" else 0)))
            return self.publish(key, kind, [[value]], {"timestamp": value}, marker=True)
        value = previous.get("timestamp", f"{now.year}. {now.month}. {now.day} "
                             f"{'오전' if now.hour < 12 else '오후'} {now.hour % 12 or 12}:{now.minute:02}:{now.second:02}  ")
        return self.publish(key, kind, [[value]], {"timestamp": value}, marker=True)

    def reusable_state(self, key):
        status, previous = self.state.get(self.repo.id, key)
        if self.force_test and status == "SUCCESS" and previous.get("force_run") != self.run_dir.name:
            return None, {}
        return status, previous

    def replace_day(self, source, rows, info, width):
        key = source.key
        sheet = self.sheets[source.kind]
        sales = source.kind == "sales"
        col = 1 if sales else 2
        key_width = 2 if sales else 1
        status, previous = self.reusable_state(key)
        details = {**info, "row_count": len(rows), "payload": digest(rows),
                   "force_run": self.run_dir.name}
        if self.state.has_other_pending_write(self.repo.id, key, sheet):
            raise RoutineError("EARLIER_SHEET_WRITE_PENDING")
        if (status == "SUCCESS" and "targets" in previous
                and all(previous.get(field) == details[field]
                        for field in ("payload", "row_count", "force_run"))):
            # A combined download changes file hashes even when this day's rows
            # are identical. Verify the saved ranges below before accepting it.
            previous = {**previous, **details}
        if status in {"SUCCESS", "WRITE_PENDING"}:
            if any(previous.get(k) != value for k, value in details.items() if k != "input_file"):
                raise RoutineError("MANUAL_REVIEW_REQUIRED")
            details = previous
            targets = [Target(**target) for target in details["targets"]]
            if any(target.sheet != sheet for target in targets):
                raise RoutineError("MANUAL_REVIEW_REQUIRED")
        else:
            keys = self.repo.used(sheet, 2, col, key_width)
            matches = [index for index, values in enumerate(keys, 2) if len(values) >= key_width
                       and (not sales or values[0] == ALIASES[source.account])
                       and day_matches(values[key_width - 1], source.query_date)]
            targets = []
            for row in matches:
                if targets and targets[-1].row + targets[-1].height == row:
                    last = targets[-1]
                    targets[-1] = Target(sheet, last.row, col, last.height + 1, width)
                else:
                    targets.append(Target(sheet, row, col, 1, width))
            if len(rows) > len(matches):
                # Use the end of the whole sheet so adjacent notes and formulas stay in place.
                end = len(self.repo.used(sheet, 2, 1)) + 2
                targets.append(Target(sheet, end, col, len(rows) - len(matches), width))
            details.update(targets=[vars(target) for target in targets],
                           target=vars(targets[0]) if targets else None)
            if targets:
                details["written_range"] = ", ".join(target.a1 for target in targets)

        updates = []
        offset = 0
        for target in targets:
            updates.append((target, rectangle(rows[offset:offset + target.height], target.height, target.width)))
            offset += target.height
        if status in {"SUCCESS", "WRITE_PENDING"} and all(
                self.repo.verify_values(target, values) for target, values in updates):
            self.state.save(self.repo.id, key, "SUCCESS", details)
            self.record(key, "SKIPPED_DUPLICATE" if status == "SUCCESS" else "SUCCESS", **details)
            return True
        snapshots = [self.repo.snapshot(target, formulas=True) for target in targets]
        if status == "SUCCESS" or (status == "WRITE_PENDING" and digest(snapshots) != details["before"]):
            raise RoutineError("MANUAL_REVIEW_REQUIRED")
        if any(isinstance(value, str) and value.startswith("=")
               for snapshot in snapshots for row in snapshot for value in row):
            raise RoutineError("TARGET_FORMULA_PRESENT")
        if targets:
            backup = self.run_dir / "backups"
            backup.mkdir(exist_ok=True)
            destination = hashlib.sha256(self.repo.id.encode()).hexdigest()
            filename = key.replace(":", "-")
            file = backup / f"{filename}-{destination}.json"
            if status != "WRITE_PENDING":
                atomic_json(file, {"ranges": [target.a1 for target in targets], "values": snapshots})
            details["before"] = digest(snapshots)
            self.state.save(self.repo.id, key, "WRITE_PENDING", details)
            self.repo.write_ranges(updates)
            if not all(self.repo.verify_values(target, values) for target, values in updates):
                raise RoutineError("WRITE_VERIFY_FAILED")
        self.state.save(self.repo.id, key, "SUCCESS", details)
        self.record(key, "SUCCESS", **details)
        return True

    def publish(self, key, kind, rows, info, *, source=None, marker=False):
        sheet = self.sheets[kind]
        status, previous = self.reusable_state(key)
        width = len(rows[0]) if rows else 0
        details = {**info, "row_count": len(rows), "payload": digest(rows)}
        if self.force_test:
            details["force_run"] = self.run_dir.name
            if status == "WRITE_PENDING" and previous.get("force_run") != self.run_dir.name:
                raise RoutineError("MANUAL_REVIEW_REQUIRED")
        elif status in {"SUCCESS", "WRITE_PENDING"} and "targets" in previous:
            if status == "WRITE_PENDING":
                raise RoutineError("MANUAL_REVIEW_REQUIRED")
            status = None
        office_height = len(self.repo.used(sheet, 2, 9, 3)) if kind == "office" else 0
        if kind == "inventory" and marker and status in {"SUCCESS", "WRITE_PENDING"}:
            old_marker = Target(**previous["target"])
            if old_marker.col == 1:
                if old_marker.sheet != sheet or (status == "WRITE_PENDING" and
                        not self.repo.verify_values(old_marker, [[previous["timestamp"]]])):
                    raise RoutineError("MANUAL_REVIEW_REQUIRED")
                status = None
        if kind == "inventory" and not marker and status in {"SUCCESS", "WRITE_PENDING"}:
            old_target = Target(**previous["target"])
            if old_target.row == 2:
                if old_target.height < 2:
                    raise RoutineError("MANUAL_REVIEW_REQUIRED")
                target = Target(old_target.sheet, 3, old_target.col, old_target.height - 1, old_target.width)
                if status == "WRITE_PENDING" and (
                        target.sheet != sheet or not self.repo.verify_values(target, rows)):
                    raise RoutineError("MANUAL_REVIEW_REQUIRED")
                previous = {**previous, "target": vars(target), "written_range": target.a1}
        if kind == "inventory" and not marker and status == "SUCCESS":
            if previous.get("preserved_formulas") or (previous.get("target")
                    and not self.repo.verify_values(Target(**previous["target"]), rows)):
                status = None
        if status == "SUCCESS":
            # A verified numeric-type repair must not turn a completed append
            # into another append, or invalidate its unchanged source identity.
            changed = {k for k, value in details.items()
                       if k != "input_file" and previous.get(k) != value}
            if changed == {"payload"} and kind in {"inventory", "sales"} and not marker and previous.get("target"):
                existing_target = Target(**previous["target"])
                verified = self.repo.verify_values(existing_target, rows)
                if existing_target.sheet == sheet and verified:
                    previous = {**previous, "payload": details["payload"]}
                    if not self.dry_run:
                        self.state.save(self.repo.id, key, "SUCCESS", previous)
            if any(previous.get(k) != value for k, value in details.items() if k != "input_file"):
                raise RoutineError("MANUAL_REVIEW_REQUIRED")
            if previous.get("target"):
                target = Target(**previous["target"])
                verified = self.repo.verify_values(target, rows)
                if target.sheet != sheet or not verified:
                    raise RoutineError("MANUAL_REVIEW_REQUIRED")
            if kind == "office" and office_height > target.height:
                # Older runs wrote only the new row count and could leave an old tail.
                status = None
            else:
                self.record(key, "SKIPPED_DUPLICATE", **previous)
                return True

        if not rows and kind != "inventory":
            if status == "WRITE_PENDING":
                raise RoutineError("MANUAL_REVIEW_REQUIRED")
            if not self.dry_run:
                self.state.save(self.repo.id, key, "SUCCESS", details)
            self.record(key, "PLANNED" if self.dry_run else "SUCCESS", **details)
            return True

        if status != "WRITE_PENDING" and self.state.has_other_pending_write(self.repo.id, key, sheet):
            raise RoutineError("EARLIER_SHEET_WRITE_PENDING")

        if status == "WRITE_PENDING":
            if any(previous.get(k) != value for k, value in details.items() if k != "input_file"):
                raise RoutineError("MANUAL_REVIEW_REQUIRED")
            target = Target(**previous["target"])
            if target.sheet != sheet:
                raise RoutineError("MANUAL_REVIEW_REQUIRED")
            details = previous
        else:
            if marker:
                target = Target(sheet, 1, 2 if kind == "inventory" else 1, 1, 1)
            elif kind == "inventory":
                old = self.repo.used(sheet, 3, 2)
                target = Target(sheet, 3, 2, max(len(rows), len(old), 1),
                                max(width, *(len(row) for row in old), 1))
            elif kind == "office":
                target = Target(sheet, 2, 9, max(len(rows), office_height), width)
            elif kind == "timestamp":
                merges = self.repo.grids[sheet].get("merges", [])
                # Supported completion badges share the same columns/end row.
                # A new full-width title row moved the anchor from AD2 to AD3.
                candidates = [m for m in merges
                              if m.get("startRowIndex") in {1, 2}
                              and (m.get("endRowIndex"), m.get("startColumnIndex"),
                                   m.get("endColumnIndex")) == (4, 29, 33)]
                if len(candidates) != 1:
                    event("메인 완료 시각 위치 확인 실패", 시트=sheet,
                          허용병합=["AD2:AG4", "AD3:AG4"], 일치수=len(candidates))
                    raise RoutineError("TIMESTAMP_MERGE_MISMATCH")
                target = Target(sheet, candidates[0]["startRowIndex"] + 1, 30, 1, 1)
                event("메인 완료 시각 위치 확인", 반영범위=target.a1)
            else:
                col = 1 if kind == "sales" else 2
                current = self.repo.used(sheet, 2, col)
                if kind == "sales":
                    existing = [row for row in current if len(row) > 1
                                and row[0] == ALIASES[source.account] and day_matches(row[1], source.query_date)]
                else:
                    existing = [row for row in current if row and day_matches(row[0], source.query_date)]
                if existing:
                    if (len(existing) == len(rows)
                            and sorted(digest([row]) for row in rectangle(existing, len(rows), width))
                            == sorted(digest([row]) for row in rectangle(rows, len(rows), width))):
                        self.record(key, "SKIPPED_DUPLICATE", **details)
                        return True
                    raise RoutineError("EXISTING_DATE_REVIEW_REQUIRED")
                row = max(len(current) + 2, self.next_planned_row.get(sheet, 2))
                target = Target(sheet, row, col, len(rows), width)
            details.update(target=vars(target), written_range=target.a1)

        planned = rows
        snapshot = self.repo.snapshot(target, formulas=True)
        inventory_data = kind == "inventory" and not marker
        if self.dry_run:
            if kind in {"sales", "fulfillment"} and not marker:
                self.next_planned_row[sheet] = target.row + target.height
            self.record(key, "PLANNED", **details)
            return True
        verified = self.repo.verify_values(target, planned)
        if status == "WRITE_PENDING" and verified:
            self.state.save(self.repo.id, key, "SUCCESS", details)
            self.record(key, "SUCCESS", **details)
            return True
        if not inventory_data and any(isinstance(value, str) and value.startswith("=") for row in snapshot for value in row):
            raise RoutineError("TARGET_FORMULA_PRESENT")
        if status == "WRITE_PENDING" and digest(snapshot) != details["before"]:
            raise RoutineError("MANUAL_REVIEW_REQUIRED")
        if kind in {"sales", "fulfillment"} and not marker and any(value is not None for row in snapshot for value in row):
            raise RoutineError("APPEND_TARGET_OCCUPIED")
        if kind == "inventory" and not marker:
            if not self.confirm_inventory(target.a1):
                raise RoutineError("MANUAL_CONFIRM_REQUIRED")
            backup = self.run_dir / "backups"
            backup.mkdir(exist_ok=True)
            # A day's downloaded files can be processed against multiple spreadsheets.
            destination = hashlib.sha256(self.repo.id.encode()).hexdigest()
            file = backup / f"inventory_sheet_b3_before_clear-{destination}-{digest(snapshot)}.json"
            if not file.exists():
                atomic_json(file, {"range": target.a1, "values": snapshot})
            else:
                stored = json.loads(file.read_text(encoding="utf-8"))
                if stored["range"] != target.a1 or digest(stored["values"]) != digest(snapshot):
                    raise RoutineError("INVENTORY_BACKUP_CONFLICT")

        details["before"] = digest(snapshot)
        self.state.save(self.repo.id, key, "WRITE_PENDING", details)
        self.repo.write_values(target, rectangle(planned, target.height, target.width))
        verified = self.repo.verify_values(target, planned)
        if not verified:
            raise RoutineError("WRITE_VERIFY_FAILED")
        self.state.save(self.repo.id, key, "SUCCESS", details)
        self.record(key, "SUCCESS", **details)
        return True

