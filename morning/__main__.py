import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys

import yaml

from .core import BusinessCalendar, RoutineError, expected_sources
from .runner import Runner, SEOUL
from .runtime import default_config, user_root, validate_settings
from .sheets import GoogleSheetsRepository
from .state import RunState
from .diagnostics import event, failure, set_context


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def load_calendar(settings, config_root):
    holiday_paths = [config_root / "config" / name for name in ("holidays.json", "company_holidays.json")]
    holidays = frozenset(
        date.fromisoformat(day) for path in holiday_paths if path.exists() for day in read_json(path)
    )
    weekend = settings.get("calendar", {}).get("weekend_is_non_business_day", True)
    if not isinstance(weekend, bool):
        raise RoutineError("CONFIG_INVALID")
    return BusinessCalendar(holidays, weekend)


def main(argv=None):
    parser = argparse.ArgumentParser(description="오전 루틴 자동 수집 및 Google Sheets 반영")
    parser.add_argument("command", choices=["run", "revenue"])
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--process-only", action="store_true")
    modes.add_argument("--collect-only", action="store_true")
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--config", default=default_config(), type=Path)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force-test", action="store_true")
    parser.add_argument("--target-date", type=date.fromisoformat)
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--playauto-login", action="store_true")
    parser.add_argument("--interactive-confirm", action="store_true")
    parser.add_argument("--replace-inventory", action="store_true")
    args = parser.parse_args(argv)
    if args.process_only and not args.run_dir:
        parser.error("--process-only requires --run-dir")
    if args.force_test and (not args.run_dir or args.dry_run or args.scheduled or args.collect_only):
        parser.error("--force-test requires a dedicated run directory and a manual write run")
    try:
        settings = yaml.safe_load(args.config.read_text(encoding="utf-8-sig"))
        config_root = args.config.resolve().parent
        from .revenue import execute_revenue
        if args.command == "revenue":
            target = args.target_date or datetime.now(SEOUL).date() - timedelta(days=1)
            preferred = (args.run_dir or user_root() / "data" / "runs" /
                         datetime.now(SEOUL).date().isoformat()).resolve()
            preferred.mkdir(parents=True, exist_ok=True)
            set_context(실행폴더=str(preferred), 집계일=target.isoformat())
            event("매출관리 시작", 검증만=args.dry_run)
            report = {"run_date": datetime.now(SEOUL).date().isoformat(),
                      "dry_run": args.dry_run, "tasks": {}}
            def record(key, status, **details):
                from .core import atomic_json
                report["tasks"][key] = {"status": status, **details}
                atomic_json(preferred / ("revenue-dry-run.json" if args.dry_run else "revenue.json"), report)
                event("매출관리 작업 결과", 작업=key, 상태=status, 오류코드=details.get("error_code"), 반영범위=details.get("written_range"))
                if status in {"FAILED", "BLOCKED"}:
                    failure(details.get("error_code") or "DEPENDENCY_BLOCKED", 작업=key)
                print(key, status, details.get("error_code", details.get("written_range", "")), flush=True)
            with RunState(user_root()) as state:
                execute_revenue(settings, args.config.resolve(), state, preferred,
                                datetime.now(SEOUL).date(), [target], args.dry_run, record)
            return 1 if any(v["status"] in {"FAILED", "BLOCKED"} for v in report["tasks"].values()) else 0
        destination, credential_file, sheets = validate_settings(settings, args.config)
        today = datetime.now(SEOUL).date()
        run_dir = (args.run_dir or user_root() / "data" / "runs" / today.isoformat()).resolve()
        set_context(실행폴더=str(run_dir), 실행일=today.isoformat())
        event("오전 루틴 시작", 예약=args.scheduled, 검증만=args.dry_run, 강제테스트=args.force_test, 처리만=args.process_only)
        calendar = load_calendar(settings, config_root)
        automation = settings.get("automation", {})
        root = user_root()

        def confirm(target):
            if args.scheduled:
                return automation.get("allow_unattended_inventory_clear") is True
            if args.replace_inventory:
                return True
            if not args.interactive_confirm and not sys.stdin.isatty():
                return False
            return input(f"{target} 기존 입력값 교체 및 백업을 승인하려면 REPLACE 입력 > ") == "REPLACE"

        with RunState(root) as state:
            repo = GoogleSheetsRepository.connect(destination, str(credential_file))
            for name in sheets.values():
                repo.grid(name)
            collection_ok = True
            if not args.process_only:
                from .browser import main as collect

                command = ["collect", "--run-dir", str(run_dir), "--config", str(args.config.resolve())]
                if args.headed:
                    command.append("--headed")
                if args.playauto_login and not args.scheduled:
                    command.append("--playauto-login")
                collection_ok = collect(command, state=state) == 0
                if args.collect_only:
                    return 0 if collection_ok else 1
            inputs = read_json(run_dir / "inputs.json")
            today = date.fromisoformat(inputs["run_date"])
            collection_file = run_dir / "collection.json"
            source_errors = read_json(collection_file).get("errors", {}) if collection_file.exists() else {}
            set_context(단계="수집 결과 검증·시트 반영")
            runner = Runner(run_dir, today, state, repo, sheets,
                            dry_run=args.dry_run, confirm_inventory=confirm, force_test=args.force_test)
            success = runner.execute(expected_sources(today, calendar,
                                     legacy_playauto=not inputs.get("playauto_range", False)),
                                     inputs["files"],
                                     automation.get("require_total_orders_for_timestamp") is True,
                                     source_errors=source_errors, empty_sources=inputs.get("empty_sources", []))
            if settings.get("revenue", {}).get("enabled", True):
                targets = [args.target_date] if args.target_date else calendar.sales_dates(today)
                set_context(단계="매출관리 집계·시트 반영")
                execute_revenue(settings, args.config.resolve(), state, run_dir, today,
                                targets, args.dry_run, runner.record)
                success = success and not any(v["status"] in {"FAILED", "BLOCKED"}
                    for key, v in runner.report["tasks"].items() if key.startswith("revenue"))
            for key, task in runner.report["tasks"].items():
                print(key, task["status"], task.get("written_range", task.get("error_code", "")))
        event("오전 루틴 종료", 결과="완료" if success and collection_ok else "일부 확인 필요", 수집완료=collection_ok, 시트처리완료=success)
        return 0 if success and collection_ok else 1
    except RoutineError as error:
        failure(str(error), error, 단계="루틴 실행")
        print(error, file=sys.stderr)
        return 2
    except (KeyError, OSError, ValueError, TypeError, yaml.YAMLError) as error:
        failure("CONFIG_OR_INPUT_INVALID", error, 단계="설정·입력 로드")
        print("CONFIG_OR_INPUT_INVALID", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

