"""Executable entry point for desktop, scheduled, and console modes."""
import argparse
import ctypes
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def restore_redirected_streams():
    """Recover QProcess pipes omitted by the Windows GUI bootloader."""
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel.GetStdHandle.restype = wintypes.HANDLE
    kernel.GetFileType.argtypes = [wintypes.HANDLE]
    kernel.GetFileType.restype = wintypes.DWORD
    for name, number, mode in (("stdin", -10, "r"), ("stdout", -11, "w"), ("stderr", -12, "w")):
        if getattr(sys, name) is not None:
            continue
        handle = kernel.GetStdHandle(number)
        if handle and kernel.GetFileType(handle) in (1, 3):
            flags = os.O_RDONLY if mode == "r" else os.O_WRONLY
            fd = msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
            stream = open(fd, mode, encoding="utf-8", errors="replace", closefd=False)
        else:
            stream = open(os.devnull, mode, encoding="utf-8")
        setattr(sys, name, stream)


def bootstrap():
    if getattr(sys, "frozen", False):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(Path(sys._MEIPASS) / "browsers")
        if sys.platform == "win32":
            restore_redirected_streams()
    for stream in (sys.stdout, sys.stderr):
        if stream and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


class LoggedStream:
    def __init__(self, stream, logger):
        self.stream = stream
        self.logger = logger
        self.buffer = ""

    def write(self, value):
        if self.stream:
            self.stream.write(value)
            self.stream.flush()
        self.buffer += value
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            if line.strip():
                from morning.diagnostics import clean
                self.logger.info(clean(line.rstrip("\r"), limit=16000))
        return len(value)

    def flush(self):
        if self.stream:
            self.stream.flush()

    def isatty(self):
        return bool(self.stream and self.stream.isatty())


def logging_setup():
    from morning.runtime import user_root

    folder = user_root() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("morning-runtime")
    logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(folder / "runtime.log", maxBytes=10_000_000,
                                  backupCount=7, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s [PID:%(process)d] %(message)s"))
    logger.addHandler(handler)
    sys.stdout = LoggedStream(sys.stdout, logger)
    sys.stderr = LoggedStream(sys.stderr, logger)


def check(arguments):
    import yaml
    from morning.__main__ import load_calendar
    from morning.core import RoutineError
    from morning.runtime import default_config, validate_settings
    from morning.sheets import GoogleSheetsRepository

    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=default_config())
    args = parser.parse_args(arguments)
    try:
        settings = yaml.safe_load(args.config.read_text(encoding="utf-8-sig"))
        spreadsheet, credential, sheets = validate_settings(settings, args.config)
        load_calendar(settings, args.config.resolve().parent)
        repo = GoogleSheetsRepository.connect(spreadsheet, str(credential))
        for sheet in sheets.values():
            repo.grid(sheet)
        print("GOOGLE_CONNECTION_PASS")
        return 0
    except RoutineError as error:
        print(error)
        return 2
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
        print("CONFIG_INVALID")
        return 2


def schedule(arguments):
    import yaml
    from morning.runtime import default_config, resources

    parser = argparse.ArgumentParser()
    parser.add_argument("--time", default="06:30")
    parser.add_argument("--config", type=Path, default=default_config())
    args = parser.parse_args(arguments)
    if not getattr(sys, "frozen", False):
        print("SCHEDULER_REQUIRES_PACKAGED_EXE")
        return 2
    if check(["--config", str(args.config)]) != 0:
        return 2
    settings = yaml.safe_load(args.config.read_text(encoding="utf-8-sig"))
    if settings.get("automation", {}).get("allow_unattended_inventory_clear") is not True:
        print("UNATTENDED_INVENTORY_CONFIRM_REQUIRED")
        return 2
    return subprocess.call([
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(resources() / "scheduler_setup.ps1"), "-Time", args.time,
        "-ExePath", sys.executable, "-ConfigPath", str(args.config.resolve()),
    ], creationflags=subprocess.CREATE_NO_WINDOW)


def self_test():
    from datetime import date
    from openpyxl import Workbook
    from playwright.sync_api import sync_playwright
    from PySide6.QtWidgets import QApplication
    from morning.core import BusinessCalendar, Source, read_export
    from morning.browser import session_state, restore_tab_storage
    from morning.runtime import VERSION
    from morning.state import RunState
    from morning.desktop import Dashboard, configure_fonts
    import win32crypt

    results = {"version": VERSION}
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        wb = Workbook()
        sheet = wb.active
        sheet.title = "vendor item metrics"
        for row in (["옵션 ID", "판매량"], ["0001", 0], ["0002", -1], ["0003", 5]):
            sheet.append(row)
        path = root / "SELLER_INSIGHTS_VENDOR_ITEM_METRICS_test.xlsx"
        wb.save(path)
        parsed = read_export(path, Source("sales", date(2026, 11, 5), "BOMNAL"))
        assert parsed.rows == [["0002", -1], ["0003", 5]]
        assert len(BusinessCalendar().sales_dates(date(2026, 11, 9))) == 3
        with RunState(root / "state") as state:
            state.save("test", "test", "SUCCESS", {"rows": 2})
            assert state.get("test", "test")[0] == "SUCCESS"
        results["processors_and_state"] = "PASS"
        protected = win32crypt.CryptProtectData(b"local-test", None, None, None, None, 1)
        assert win32crypt.CryptUnprotectData(protected, None, None, None, 1)[1] == b"local-test"
        results["windows_dpapi"] = "PASS"
        with sync_playwright() as pw:
            from morning.runtime import resources
            chrome_only = (resources() / "chrome-only.flag").exists()
            browser = pw.chromium.launch(channel="chrome" if chrome_only else None)
            context = browser.new_context()
            context.route("https://app.playauto.io/**", lambda route: route.fulfill(body="OK"))
            page = context.new_page()
            page.goto("https://app.playauto.io")
            page.evaluate("sessionStorage.setItem('packaged-test', 'value')")
            session_state(root, "playauto", context)
            saved = session_state(root, "playauto")
            context2 = browser.new_context()
            context2.route("https://app.playauto.io/**", lambda route: route.fulfill(body="OK"))
            restore_tab_storage(context2, saved)
            page2 = context2.new_page()
            page2.goto("https://app.playauto.io")
            assert page2.evaluate("sessionStorage.getItem('packaged-test')") == "value"
            browser.close()
        results["installed_chrome_and_session" if chrome_only else "bundled_chromium_and_session"] = "PASS"
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        previous_root = os.environ.get("MORNING_ROUTINE_HOME")
        os.environ["MORNING_ROUTINE_HOME"] = str(root / "fresh-user")
        try:
            app = QApplication.instance() or QApplication([])
            configure_fonts(app)
            window = Dashboard()
            window.show()
            app.processEvents()
            window.close()
            app.processEvents()
        finally:
            if previous_root is None:
                os.environ.pop("MORNING_ROUTINE_HOME", None)
            else:
                os.environ["MORNING_ROUTINE_HOME"] = previous_root
        results["desktop_clean_setup"] = "PASS"
    print(json.dumps(results, ensure_ascii=False))
    return 0


def main():
    bootstrap()
    args = sys.argv[1:]
    from morning.update_integration import relay
    try:
        relayed = relay(args)
    except RuntimeError as error:
        ctypes.windll.user32.MessageBoxW(None, str(error), "MRA 실행 확인", 0x30)
        return 2
    if relayed is not None:
        return relayed
    if args[:1] == ["--version"]:
        from morning.runtime import VERSION
        print(VERSION)
        return 0
    if args[:1] == ["self-test"]:
        return self_test()
    logging_setup()
    from morning.diagnostics import event
    from morning.runtime import VERSION
    event("프로세스 시작", 버전=VERSION, 실행종류=args[0] if args else "GUI", 예약="--scheduled" in args)
    if args[:1] == ["keep-sessions"]:
        from morning.keeper import main as keep_sessions
        return keep_sessions()
    if not args or args == ["--gui"]:
        from morning.portable import first_run_import
        if not first_run_import():
            return 0
        from morning.desktop import main as desktop
        return desktop()
    from morning.keeper import pause_keeper

    with pause_keeper():
        return command_main(args)


def command_main(args):
    if args[0] == "browser":
        from morning.browser import main as browser
        return browser(args[1:])
    if args[0] == "check":
        return check(args[1:])
    if args[0] == "schedule":
        return schedule(args[1:])
    from morning.__main__ import main as routine
    result = routine(args)
    if "--scheduled" in args:
        print("오전 루틴 완료" if result == 0 else "오전 루틴 일부 작업 확인 필요")
    return result


if __name__ == "__main__":
    raise SystemExit(main())
