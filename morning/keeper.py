"""Refresh account sessions periodically, closing browsers between checks."""
from contextlib import contextmanager
from datetime import datetime
import ctypes
import json
import os
from pathlib import Path
import sqlite3
import time

import yaml

from .core import RoutineError, atomic_json
from .runtime import default_config, user_root
from .runner import SEOUL
from .state import RunState
from .diagnostics import event, failure


def process_alive(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return ctypes.get_last_error() == 5
    kernel.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    code = ctypes.c_ulong()
    try:
        return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
    finally:
        kernel.CloseHandle(handle)


def pause_requested(root):
    folder = root / "keeper-requests"
    active = False
    for request in folder.glob("*.pause"):
        if process_alive(int(request.stem)):
            active = True
        else:
            request.unlink(missing_ok=True)
    return active


@contextmanager
def pause_keeper():
    root = user_root()
    folder = root / "keeper-requests"
    folder.mkdir(parents=True, exist_ok=True)
    request = folder / f"{os.getpid()}.pause"
    request.touch()
    previous = os.environ.get("MRA_KEEPER_YIELD")
    os.environ["MRA_KEEPER_YIELD"] = "1"
    try:
        yield
    finally:
        request.unlink(missing_ok=True)
        if previous is None:
            os.environ.pop("MRA_KEEPER_YIELD", None)
        else:
            os.environ["MRA_KEEPER_YIELD"] = previous


class KeeperReporter:
    """Display status is best effort; failure must not stop session maintenance."""
    def __init__(self, root, accounts):
        self.path = root / "keeper-status.json"
        self.accounts = accounts
        self.failed = False
        self.last_warning = None

    def __call__(self, state):
        try:
            atomic_json(self.path, {
                "state": state, "checked_at": datetime.now(SEOUL).isoformat(),
                "accounts": self.accounts,
            })
        except OSError as error:
            now = time.monotonic()
            if self.last_warning is None or now - self.last_warning >= 60:
                failure("KEEPER_STATUS_WRITE_FAILED", error, 단계="로그인 유지 상태 표시 저장", 파일=str(self.path), 상주동작="계속 진행")
                self.last_warning = now
            self.failed = True
            return False
        if self.failed:
            event("로그인 유지 상태 파일 저장 복구", 파일=str(self.path))
            self.failed = False
            self.last_warning = None
        return True


def main():
    from playwright.sync_api import sync_playwright
    from .browser import LANDING, session_state, site_context
    from .auto_login import ensure_authenticated
    from .runtime import login_credentials_path

    root = user_root()
    root.mkdir(parents=True, exist_ok=True)
    singleton = sqlite3.connect(root / "keeper-lock.sqlite", timeout=0)
    try:
        singleton.execute("BEGIN EXCLUSIVE")
    except sqlite3.OperationalError:
        singleton.close()
        return 0
    stop = root / "keeper.stop"
    stop.unlink(missing_ok=True)
    accounts = {}

    report = KeeperReporter(root, accounts)

    try:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
        report("STARTING")
        with sync_playwright() as playwright:
            while not stop.exists():
                if pause_requested(root):
                    report("PAUSED")
                    time.sleep(1)
                    continue
                cfg = yaml.safe_load(default_config().read_text(encoding="utf-8-sig"))
                interrupted = False
                for site, landing in LANDING.items():
                    if stop.exists() or pause_requested(root):
                        interrupted = True
                        break
                    settings = cfg.get("browser", {}).get(site, {})
                    try:
                        with RunState(root):
                            if pause_requested(root):
                                interrupted = True
                                break
                            with site_context(
                                    playwright, root, site,
                                    settings.get("channel", "chromium" if site == "playauto" else "chrome"),
                                    False, True, background=True,
                                    login=not (root / "auth" / f"{site}.dpapi").exists()
                                    and login_credentials_path(site).exists()) as context:
                                page = context.pages[0] if context.pages else context.new_page()
                                page.set_default_timeout(10000)
                                page.set_default_navigation_timeout(15000)
                                page.goto(landing, wait_until="domcontentloaded")
                                page = ensure_authenticated(page, site, settings, root)
                                session_state(root, site, context, page=page)
                                accounts[site] = {"status": "READY",
                                                  "checked_at": datetime.now(SEOUL).isoformat()}
                    except Exception as error:
                        if isinstance(error, RoutineError) and str(error) == "DUPLICATE_RUN":
                            interrupted = True
                            break
                        code = str(error) if isinstance(error, RoutineError) else "SESSION_CHECK_FAILED"
                        accounts[site] = {"status": "ATTENTION", "error": code,
                                          "checked_at": datetime.now(SEOUL).isoformat()}
                        if code == "AUTO_LOGIN_COOLDOWN":
                            try:
                                attempt = json.loads((root / "auth" / f"{site}-login-attempt.json").read_text(encoding="utf-8"))
                                accounts[site]["retry_at"] = datetime.fromtimestamp(
                                    attempt["attempted_at"] + 1800, SEOUL).isoformat()
                            except (OSError, ValueError, KeyError, TypeError):
                                pass
                    report("MONITORING")
                if interrupted:
                    report("PAUSED")
                    time.sleep(1)
                    continue
                # All browser contexts and the collection lock are closed before idle.
                report("IDLE")
                deadline = time.monotonic() + 600
                while time.monotonic() < deadline and not stop.exists() and not pause_requested(root):
                    time.sleep(1)
        report("STOPPED")
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
        singleton.close()
    return 0
